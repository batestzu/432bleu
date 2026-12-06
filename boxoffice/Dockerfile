FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# Requests reach us through Caddy -> Traefik, so the TCP peer is always Traefik's
# container address. Without trusting the proxies' X-Forwarded-For, every visitor
# looked like that one address and shared ONE rate-limit bucket (10 code entries a
# minute for the whole audience at doors; code review 2026-11-16, finding 2).
# Trust only Docker's private ranges: this port is not published, so only
# containers can reach it. With a list (not "*"), uvicorn walks X-Forwarded-For
# from the right and stops at the first untrusted address -- the visitor Caddy
# saw -- so a forged header from a visitor is never what we key on.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--forwarded-allow-ips", "172.16.0.0/12,10.0.0.0/8,192.168.0.0/16"]
