# syntax=docker/dockerfile:1
FROM python:3.11-slim-bookworm AS builder
WORKDIR /build
COPY pyproject.toml README.md ./
COPY researchwiki/ ./researchwiki/
RUN python -m pip install --no-cache-dir --prefix=/install .

FROM python:3.11-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/workspace
COPY --from=builder /install/ /usr/local/
COPY docker/entrypoint.py docker/workspace.py docker/config.docker.yaml /opt/researchwiki/
COPY schema/ /opt/researchwiki/schema/
COPY purpose.md /opt/researchwiki/purpose.md
RUN groupadd --gid 10001 researchwiki \
    && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /workspace researchwiki \
    && install -d -o 10001 -g 10001 -m 0700 /workspace \
    && touch /workspace/.rw-docker-volume \
    && chown 10001:10001 /workspace/.rw-docker-volume \
    && chmod 0600 /workspace/.rw-docker-volume \
    && python -c "from pathlib import Path; import researchwiki.web.app as a; assert (a.STATIC_ROOT / 'index.html').is_file(); assert (a.STATIC_ROOT / 'vendor/pdfjs/pdf.worker.min.mjs').is_file()"
WORKDIR /workspace
USER 10001:10001
EXPOSE 8765
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=5 \
    CMD ["python", "-c", "import json,urllib.request; h=json.load(urllib.request.urlopen('http://127.0.0.1:8765/health',timeout=3)); assert h['status']=='ok' and h['storage']['ready']"]
ENTRYPOINT ["python", "/opt/researchwiki/entrypoint.py"]
CMD ["serve"]
