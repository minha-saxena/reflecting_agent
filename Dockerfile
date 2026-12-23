FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app
COPY streamlit_app ./streamlit_app
COPY .streamlit ./.streamlit

RUN useradd --create-home --uid 1000 appuser
USER appuser

EXPOSE 8000 8501

# Default: API. docker-compose overrides the command for the UI service.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
