# hash:sha256:eb5048c368c2b295aff083e73dc92d808465233602c27ca55607322ada09858d
ARG REGISTRY_HOST
FROM $REGISTRY_HOST/codeocean/mambaforge3:24.5.0-0-python3.12.4-ubuntu22.04

ARG DEBIAN_FRONTEND=noninteractive
ARG GIT_ASKPASS
COPY git-ask-pass /

RUN pip install -U --no-cache-dir \
    boto3==1.38.27 \
    probeinterface==0.5.0 \
    s3fs==2025.5.1 \
    spikeinterface[full]==0.105.2

COPY postInstall /
RUN --mount=type=secret,id=secrets . /run/secrets/secrets \
    && /postInstall
