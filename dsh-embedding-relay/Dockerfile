FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY semantic-relay.py local-relay.py .
EXPOSE 8796 8797
# semantic relay needs DEEPSEEK_API_KEY; local relay is fully offline after the first model download
CMD ["python", "semantic-relay.py"]
