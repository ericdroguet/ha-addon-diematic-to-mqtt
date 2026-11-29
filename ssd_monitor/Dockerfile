FROM python:3.12-slim-trixie
RUN apt-get update && apt-get install -y --no-install-recommends smartmontools systemd && rm -rf /var/lib/apt/lists/* && pip install --no-cache-dir paho-mqtt==2.1.0
WORKDIR /app
COPY monitor.py test_monitor.py /app/
RUN python -m py_compile monitor.py && python -m unittest -v test_monitor
CMD ["python","-u","/app/monitor.py"]
