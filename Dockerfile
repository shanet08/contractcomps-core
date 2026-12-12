# One college's copy of ContractComps. Public-source code and data only (see PROVENANCE.md).
# Build: docker build -t contractcomps .   Run: see docs/COLLEGE_SETUP.md
FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# Settings, the encrypted API key, the usage log and the last library release live here (mount a volume).
ENV CC_DATA=/data
VOLUME /data
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
