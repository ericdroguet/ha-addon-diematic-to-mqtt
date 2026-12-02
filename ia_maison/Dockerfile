FROM python:3.12-alpine
WORKDIR /app
COPY app.py thermal.py inertia.py hydraulic.py test_hydraulic.py test_app.py test_thermal.py dashboard.html config.yaml decision_preview.py decision_preview.html knowledge_preview.py /app/
RUN python -m py_compile app.py thermal.py inertia.py hydraulic.py decision_preview.py knowledge_preview.py && python -m unittest -v test_app test_thermal test_hydraulic
CMD ["python3","-u","/app/app.py"]
