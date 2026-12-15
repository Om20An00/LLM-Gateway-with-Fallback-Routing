"""Write the OpenAPI document to docs/openapi.json (import it into Postman/Insomnia, or publish it)."""
import json
import os

os.environ.setdefault("OTEL_ENABLED", "false")
from app.main import app  # noqa: E402

with open("docs/openapi.json", "w") as fh:
    json.dump(app.openapi(), fh, indent=2)
print("wrote docs/openapi.json")
