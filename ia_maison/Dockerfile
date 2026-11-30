FROM python:3.12-alpine
WORKDIR /app
COPY app.py thermal.py inertia.py test_app.py test_thermal.py dashboard.html config.yaml /app/
RUN python -m py_compile app.py thermal.py inertia.py && python -m unittest -v test_app test_thermal
CMD ["python3","-u","/app/app.py"]
