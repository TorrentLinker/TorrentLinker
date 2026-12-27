# The VPN engine: one version per release, checked against the fingerprint its authors publish.
# To change it: version, both fingerprints, docs/third-party.md, then tests/test_network_tunnels.py.
FROM python:3.12-slim AS engine-amd64
ADD --checksum=sha256:4ee312005becc6cdb9315508f42238d2908eac62cde895d2000aa278ec7feeec https://github.com/SagerNet/sing-box/releases/download/v1.14.11/sing-box-1.14.11-linux-amd64.tar.gz /engine.tar.gz

FROM python:3.12-slim AS engine-arm64
ADD --checksum=sha256:ec4d676f4f92b6f75065eb9b8e5ea9a3f4181d0624ba1517b5bebd4409bf4182 https://github.com/SagerNet/sing-box/releases/download/v1.14.11/sing-box-1.14.11-linux-arm64.tar.gz /engine.tar.gz

FROM engine-${TARGETARCH:-amd64} AS engine
RUN mkdir /engine && tar -xzf /engine.tar.gz -C /engine --strip-components=1 --no-same-owner && chmod 755 /engine/sing-box

FROM python:3.12-slim
ARG TL_UID=1000
ARG TL_GID=1000
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TL_CONFIG_DIR=/config TL_WEB_HOST=0.0.0.0 TL_WEB_PORT=8787
RUN apt-get update && apt-get install -y --no-install-recommends libmediainfo0v5 ffmpeg poppler-utils mesa-va-drivers unrar-free p7zip-full tini util-linux \
       chromium chromium-l10n tigervnc-standalone-server xauth tor \
    && find /usr/lib/chromium/locales -type f ! -name 'en-*' ! -name 'fr*' -delete \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid ${TL_GID} torrentlinker \
    && useradd --uid ${TL_UID} --gid ${TL_GID} --create-home torrentlinker \
    && mkdir -m 700 /config && chown ${TL_UID}:${TL_GID} /config
COPY --from=engine /engine/sing-box /usr/local/bin/sing-box
COPY --from=engine /engine/LICENSE /usr/share/doc/sing-box/LICENSE
WORKDIR /app
COPY pyproject.toml /app/
COPY src /app/src
COPY docs /app/docs
RUN pip install --no-cache-dir '.[web,client]'
USER torrentlinker
VOLUME ["/config"]
EXPOSE 8787
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8787/healthz', timeout=3)"
ENTRYPOINT ["python", "-m", "torrentlinker.container_entrypoint"]
