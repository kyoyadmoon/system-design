import os
import socket

from fastapi import FastAPI

INSTANCE_ID = os.getenv("HOSTNAME", socket.gethostname())

app = FastAPI(title="protected-app")


@app.get("/healthz")
def healthz():
    return {"ok": True, "service": "app", "instance": INSTANCE_ID}


@app.get("/api")
def api():
    return {"data": "hello from the protected app", "instance": INSTANCE_ID}
