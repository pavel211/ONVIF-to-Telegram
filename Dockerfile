FROM alpine:3.22

RUN apk add --no-cache \
    ffmpeg \
    python3 \
    py3-pip \
    ca-certificates \
    tzdata \
    bash

RUN pip3 install --no-cache-dir --break-system-packages \
    onvif-zeep \
    requests \
    pysocks

RUN mkdir -p /app /video

WORKDIR /app

COPY app/ /app/

CMD ["python3", "/app/main.py"]
