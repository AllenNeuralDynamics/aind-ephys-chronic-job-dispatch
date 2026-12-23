import warnings

warnings.filterwarnings("ignore")
warnings.filterwarnings("ignore", category=DeprecationWarning)

# GENERAL IMPORTS
import argparse
import sys
import numpy as np
import warnings
from pathlib import Path
import json
import logging
import boto3
from botocore import UNSIGNED
from botocore.client import Config


# SPIKEINTERFACE
import spikeinterface as si
import spikeinterface.extractors as se
import spikeinterface.preprocessing as spre

from spikeinterface.core.core_tools import SIJsonEncoder

from probe_geometry import check_serialized, correct_probe_geometry


data_folder = Path("../data")
results_folder = Path("../results")


# Define argument parser
parser = argparse.ArgumentParser(description="Dispatch jobs for CHRONIC ephys pipeline")

s3_path_group = parser.add_mutually_exclusive_group()
s3_path_help = "Path to s3 compressed zarr folder."
s3_path_group.add_argument("--s3-path", default=None, help=s3_path_help)
s3_path_group.add_argument("static_s3_path", nargs="?", default=None, help=s3_path_help)

chunk_duration_group = parser.add_mutually_exclusive_group()
chunk_duration_help = "Duration of each chunk in h. Use -1 to turn off chunking"
chunk_duration_group.add_argument("--chunk-duration", default=1, help=chunk_duration_help)
chunk_duration_group.add_argument("static_chunk_duration", nargs="?", default=None, help=chunk_duration_help)

inter_chunk_duration_group = parser.add_mutually_exclusive_group()
inter_chunk_duration_help = "Inter-chunk duration of each chunk in h."
inter_chunk_duration_group.add_argument("--inter-chunk-duration", default=24, help=inter_chunk_duration_help)
inter_chunk_duration_group.add_argument("static_inter_chunk_duration", nargs="?", default=None, help=inter_chunk_duration_help)

split_group = parser.add_mutually_exclusive_group()
split_help = "Whether to process different groups separately. Default: split groups"
split_group.add_argument("--no-split-groups", action="store_true", help=split_help)
split_group.add_argument("static_split_groups", nargs="?", default="false", help=split_help)

start_hour_group = parser.add_mutually_exclusive_group()
start_hour_help = "Start time in h."
start_hour_group.add_argument("--start-time-h", default=None, help=start_hour_help)
start_hour_group.add_argument("static_start_time_h", nargs="?", default=None, help=start_hour_help)

end_hour_group = parser.add_mutually_exclusive_group()
end_hour_help = "End time in h."
end_hour_group.add_argument("--end-time-h", default=None, help=end_hour_help)
end_hour_group.add_argument("static_end_time_h", nargs="?", default=None, help=end_hour_help)

skip_times_group = parser.add_mutually_exclusive_group()
skip_times_help = "Whether to skip timestamps for processing"
skip_times_group.add_argument("--skip-times", action="store_true", help=skip_times_help)
skip_times_group.add_argument("static_skip_times", nargs="?", default="false", help=skip_times_help)

invert_group = parser.add_mutually_exclusive_group()
invert_help = "Whether to invert the signal"
invert_group.add_argument("--invert", action="store_true", help=invert_help)
invert_group.add_argument("static_invert", nargs="?", default="false", help=invert_help)

# parse which shanks/recording groups to process
shank_selection_group = parser.add_mutually_exclusive_group()
shank_selection_help = (
    "Comma-separated list of channel group (shank) IDs to process, e.g. '0,2'. "
    "Use 'all' (default) to process all available groups."
)
shank_selection_group.add_argument("--shank-selection", default="all", help=shank_selection_help)
shank_selection_group.add_argument("static_shank_selection", nargs="?", default=None, help=shank_selection_help)

probe_correction_group = parser.add_mutually_exclusive_group()
probe_correction_help = (
    "Whether to check the probe geometry against probeinterface's catalog and correct it when it is "
    "the catalog layout shifted per shank, as OpenEphys.Onix1 writes it (see probe_geometry.py). Default: true"
)
probe_correction_group.add_argument("--probe-correction", default="true", choices=["true", "false"], help=probe_correction_help)
probe_correction_group.add_argument("static_probe_correction", nargs="?", default=None, help=probe_correction_help)


if __name__ == "__main__":
    args = parser.parse_args()

    S3_PATH = args.static_s3_path or args.s3_path
    assert S3_PATH is not None, "S3 path must be provided"
    CHUNK_DURATION = float(args.static_chunk_duration or args.chunk_duration)
    INTER_CHUNK_DURATION = float(args.static_inter_chunk_duration or args.inter_chunk_duration)
    SPLIT_GROUPS = (
        True if args.static_split_groups and args.static_split_groups.lower() == "true" else not args.no_split_groups
    )
    START_TIME_H = args.static_start_time_h or args.start_time_h
    if START_TIME_H is not None and START_TIME_H == "":
        START_TIME_H = None
    END_TIME_H = args.static_end_time_h or args.end_time_h
    if END_TIME_H is not None and END_TIME_H == "":
        END_TIME_H = None
    SKIP_TIMES = True if args.static_skip_times and args.static_skip_times.lower() == "true" else args.skip_times
    INVERT = True if args.static_invert and args.static_invert.lower() == "true" else args.invert
    SHANK_SELECTION = args.static_shank_selection or args.shank_selection
    PROBE_CORRECTION = (args.static_probe_correction or args.probe_correction).strip().lower() != "false"

    logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(message)s")

    logging.info(f"Running job dispatcher with the following parameters:")
    logging.info(f"\tS3 PATH: {S3_PATH}")
    logging.info(f"\tCHUNK_DURATION: {CHUNK_DURATION}")
    logging.info(f"\tINTER_CHUNK_DURATION: {INTER_CHUNK_DURATION}")
    logging.info(f"\tSTART_TIME_H: {START_TIME_H}")
    logging.info(f"\tEND_TIME_H: {END_TIME_H}")
    logging.info(f"\tINVERT: {INVERT}")
    logging.info(f"\tSHANK_SELECTION: {SHANK_SELECTION}")
    logging.info(f"\tPROBE_CORRECTION: {PROBE_CORRECTION}")

    logging.info(f"Parsing CHRONIC input folder")
    recording_dict = {}

    # Create an anonymous S3 client
    s3 = boto3.client('s3')
    s3_unsigned = boto3.client('s3', config=Config(signature_version=UNSIGNED))

    if S3_PATH.endswith("/"):
        s3_path = S3_PATH[:-1]
    else:
        s3_path = S3_PATH

    # add ecephys/ecephys_compressed
    session_s3_path = s3_path
    s3_path = f"{s3_path}/ecephys/ecephys_compressed/experiment1_AmplifierData.zarr"

    slash_splits = s3_path.split("//")[1].split("/")
    bucket_name = slash_splits[0]
    session_name = slash_splits[1]
    stream_name = slash_splits[-1]
    stream_name = stream_name[:stream_name.find(".zarr")]

    logging.info(f"\tSession name: {session_name}")

    recording_name = f"{stream_name}_recording"
    recording_full = si.load(s3_path)
    fs = recording_full.sampling_frequency

    # Probe geometry: checked against probeinterface's catalog and corrected (before any
    # slicing, so every job carries it)
    corrected_positions = None
    if PROBE_CORRECTION:
        probe_correction, corrected_positions = correct_probe_geometry(recording_full)
        logging.info(f"\tProbe correction: {probe_correction['status']}")
        for key in ("probe_name", "model", "ground_truth", "source_layout", "shift_um", "reason"):
            if key in probe_correction:
                logging.info(f"\t\t{key}: {probe_correction[key]}")
        if probe_correction["status"] == "mismatch":
            logging.warning("\tProbe left as uploaded: it is not the catalog layout shifted per shank")
    else:
        probe_correction = {"status": "off"}
        logging.info("\tProbe correction: off (probe as uploaded)")

    # invert the signal
    if INVERT:
        logging.info(f"\tInverting signal polarity")
        recording_full = spre.scale(recording_full, gain=-1)

    logging.info(f"\tLoaded full recording: {recording_full}")

    if START_TIME_H is not None or END_TIME_H is not None:
        start_time_s = float(START_TIME_H) * 3600 if START_TIME_H else 0
        end_time_s = float(END_TIME_H) * 3600 if END_TIME_H else recording_full.get_end_time()
        # We avoid time_slice because it requires reading the entire time vector in mem
        start_frame = int(start_time_s * fs)
        end_frame = int(end_time_s * fs)
        recording = recording_full.frame_slice(start_frame=start_frame, end_frame=end_frame)
        logging.info(f"\tTime-sliced recording: {recording}")
    else:
        recording = recording_full

    time_concat_info = None
    if CHUNK_DURATION > 0:
        assert INTER_CHUNK_DURATION > CHUNK_DURATION
        chunk_duration_s = CHUNK_DURATION * 3600
        inter_chunk_duration_s = INTER_CHUNK_DURATION * 3600
        start_time = recording.get_start_time()
        end_time = recording.get_end_time()
        start_times = np.arange(0, end_time - start_time, inter_chunk_duration_s)

        logging.info(f"\tConcatenating {len(start_times)} chunks")

        recording_list = []
        time_concat_info = []
        for start_time_ in start_times:
            end_time_ = np.min([start_time_ + chunk_duration_s, end_time - start_time])
            start_frame = int(start_time_ * fs)
            end_frame = min(int(end_time_ * fs), recording.get_num_samples())
            if end_frame <= start_frame:
                continue
            rec_sub = recording.frame_slice(start_frame=start_frame, end_frame=end_frame)
            time_info = {
                "t_start": rec_sub.get_start_time(),
                "t_end": rec_sub.get_end_time(),
                "num_samples": rec_sub.get_num_samples(),
            }
            time_concat_info.append(time_info)
            recording_list.append(rec_sub)

        # final concatenation
        recording_concat = si.concatenate_recordings(recording_list)
        logging.info(f"\tConcatenated recording: {recording_concat}")
    else:
        recording_concat = recording
        time_info = None
        
    recording_dict[(session_name, recording_name)] = {}
    recording_dict[(session_name, recording_name)]["raw"] = recording_concat
    if time_concat_info is not None:
        recording_dict[(session_name, recording_name)]["time_concat_info"] = time_concat_info

    # populate job dict list
    job_dict_list = []
    logging.info("Recording to be processed in parallel:")
    for session_recording_name in recording_dict:
        session_name, recording_name = session_recording_name
        recording = recording_dict[session_recording_name]["raw"]
        time_concat_info = recording_dict[(session_name, recording_name)].get("time_concat_info")

        recordings = [recording]
        if time_concat_info is not None:
            time_concat_info_list = [time_concat_info]
        else:
            time_concat_info_list = [None]

        for recording_index, recording in enumerate(recordings):
            recording_name_segment = f"{recording_name}{recording_index + 1}"

            duration = np.round(recording.get_total_duration(), 2)
            time_concat_info = time_concat_info_list[recording_index]

            # if multiple channel groups, process in parallel
            if SPLIT_GROUPS and len(np.unique(recording.get_channel_groups())) > 1:
                
                # Process groups based on shank selection inputs
                if SHANK_SELECTION is not None and SHANK_SELECTION.lower() != "all":
                    selected_groups = [g.strip() for g in SHANK_SELECTION.split(",")]
                else:
                    selected_groups = None  # None means "process all"

                for group_name, recording_group in recording.split_by("group").items():
                    # Skip group if it is not in selected groups
                    if selected_groups is not None and str(group_name) not in selected_groups:
                        logging.info(f"\tSkipping group {group_name} (not in shank selection)")
                        continue

                    recording_name_group = f"{recording_name_segment}_group{group_name}"
                    job_dict = dict(
                        session_name=session_name,
                        recording_name=str(recording_name_group),
                        recording_dict=recording_group.to_dict(recursive=True),
                        duration=duration,
                        session_s3_path=session_s3_path,
                        skip_times=SKIP_TIMES,
                        debug=False,
                    )
                    rec_str = f"\t{recording_name_group}\n\t\tDuration {duration} s - Num. channels: {recording_group.get_num_channels()}"
                    if time_concat_info is not None:
                        job_dict["time_concat_info"] = time_concat_info
                        rec_str += " (has time concat info)"
                    logging.info(rec_str)
                    job_dict_list.append(job_dict)
            else:
                job_dict = dict(
                    session_name=session_name,
                    recording_name=str(recording_name_segment),
                    recording_dict=recording.to_dict(recursive=True),
                    duration=duration,
                    session_s3_path=session_s3_path,
                    skip_times=SKIP_TIMES,
                    debug=False,
                )
                rec_str = f"\t{recording_name_segment}\n\t\tDuration: {duration} s - Num. channels: {recording.get_num_channels()}"
                if time_concat_info is not None:
                    job_dict["time_concat_info"] = time_concat_info
                    rec_str += " (has time concat info)"
                logging.info(rec_str)
                job_dict_list.append(job_dict)

    if not results_folder.is_dir():
        results_folder.mkdir(parents=True)

    for i, job_dict in enumerate(job_dict_list):
        job_dict["probe_correction"] = probe_correction
        if corrected_positions is not None:
            # What downstream capsules will load: the job as written to json
            serialized = json.loads(json.dumps(job_dict["recording_dict"], cls=SIJsonEncoder))
            num_probes = check_serialized(serialized, corrected_positions)
            logging.info(f"\t{job_dict['recording_name']}: corrected probe in all {num_probes} recordings of the job")
        with open(results_folder / f"job_{i}.json", "w") as f:
            json.dump(job_dict, f, indent=4, cls=SIJsonEncoder)

    ecephys_metadata_folder = results_folder / "ecephys_session"
    ecephys_metadata_folder.mkdir()

    metadata_json_files = ["data_description", "subject", "rig", "session", "processing"]
    num_metadata_downloaded = 0
    for metadata_file_name in metadata_json_files:
        try:
            key = f"{session_name}/{metadata_file_name}.json"
            s3.download_file(bucket_name, key, ecephys_metadata_folder / f'{metadata_file_name}.json')
            num_metadata_downloaded += 1
        except Exception as e:
            # try unsigned
            try:
                s3_unsigned.download_file(bucket_name, key, ecephys_metadata_folder / f'{metadata_file_name}.json')
                num_metadata_downloaded += 1
            except Exception as e2:
                logging.info(f"Could not download {metadata_file_name}.json. Error: {e2}")
    if num_metadata_downloaded == 0:
        # Every Code Ocean pipeline connection needs at least one file: an empty
        # ecephys_session folder uploads nothing and fails the pipeline
        (ecephys_metadata_folder / "no_metadata.txt").write_text(
            f"No metadata json found at s3://{bucket_name}/{session_name}/ "
            f"({', '.join(f'{n}.json' for n in metadata_json_files)})\n"
        )
        logging.info("No session metadata found: wrote ecephys_session/no_metadata.txt")
    logging.info(f"Generated {len(job_dict_list)} job config files")
