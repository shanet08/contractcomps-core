# One college's copy of ContractComps. Public-source code and data only (see PROVENANCE.md).
# Build: docker build -t contractcomps .   Run: see docs/COLLEGE_SETUP.md
FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# Run as a plain user. It owns /data and /app's data files, since a pulled library release is re-applied into /app at start.
RUN useradd --system --uid 10001 cc && mkdir -p /data && chown -R cc /data /app
USER cc
# Settings, the encrypted API key, the usage log and the last library release live here (mount a volume).
ENV CC_DATA=/data
VOLUME /data
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
