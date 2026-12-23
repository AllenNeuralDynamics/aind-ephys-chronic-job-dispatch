# hash:sha256:13cc8f1b2e49bfdb9da95cb50e10aa2de72c7b7879ced1407e5b715aac7a1b8f
ARG REGISTRY_HOST
FROM $REGISTRY_HOST/codeocean/mambaforge3:24.5.0-0-python3.12.4-ubuntu22.04

ARG DEBIAN_FRONTEND=noninteractive
ARG GIT_ASKPASS
COPY git-ask-pass /

RUN pip install -U --no-cache-dir \
    boto3==1.38.27 \
    probeinterface==0.5.0 \
    s3fs==2025.5.1 \
    spikeinterface[full]==0.105.2 \
    wavpack-numcodecs==0.2.2

COPY postInstall /
RUN --mount=type=secret,id=secrets . /run/secrets/secrets \
    && /postInstall
