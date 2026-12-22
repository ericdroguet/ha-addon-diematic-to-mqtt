FROM python:3.12-alpine
WORKDIR /app
COPY requirements.txt /app/
RUN pip install --no-cache-dir -r requirements.txt
COPY weather_forecast.py test_weather_forecast.py /app/
COPY heating_journal.py heating_history.py heating_observations.py heating_local_decision.py heating_trial_status.py heating_dashboard_http.py heating_dashboard_ui.py heating_replay.json test_heating*.py /app/
COPY circuit_anticipation.py circuit_c.py circuit_energy_pairs.py circuit_report_coverage.py test_circuit_*.py /app/
COPY boost_learning.py boost_observer.py test_boost_*.py /app/
COPY house_control.py test_house_control.py active_control.py test_active_control.py app.py thermal.py inertia.py hydraulic.py test_hydraulic.py test_app.py test_thermal.py dashboard.html config.yaml decision_preview.py decision_preview.html knowledge_preview.py thermal_episode.py phase_observer.py test_thermal_episode.py test_phase_observer.py supervised_schedule.py supervised_web.py supervised.html supervised_transport.py supervised_session.py supervised_runner.py test_supervised_web.py test_supervised_transport.py test_supervised_session.py test_supervised_runner.py arbiter.py test_arbiter.py /app/
COPY wilo_flow_proof.py wilo_observation.py test_wilo_observation.py /app/
COPY circuit_shadow.py shadow_*.py test_shadow_*.py /app/
COPY observer_only.py observer_only.html test_observer_only*.py /app/
COPY pilot.py test_pilot.py policy_v21.py test_policy_v21.py /app/
RUN python -m py_compile *.py && python -m unittest -v
CMD ["python3","-u","/app/pilot.py"]
