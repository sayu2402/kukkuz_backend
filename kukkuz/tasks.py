from .celery_app import app


@app.task(bind=True, ignore_result=False)
def foundation_smoke(self, nonce: str) -> dict[str, str]:
    return {"nonce": nonce, "worker": self.request.hostname}
