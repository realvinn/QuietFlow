# Minimal image to run QuietFlow's hermetic test suite reproducibly — the same
# thing CI's Linux job does. NOTE: the QuietFlow GUI app is Windows-first and
# does NOT run in this container (no Tk, PortAudio, tray, or global hotkeys).
# This image is for contributors who want "clone -> build -> tests pass".
FROM python:3.12-slim

WORKDIR /app

# The pure-logic tests need only these two packages (no PortAudio/Tk/onnxruntime).
RUN pip install --no-cache-dir requests python-dotenv

COPY . .

CMD ["python", "-m", "unittest", "discover", "-s", "tests", "-t", ".", "-v"]
