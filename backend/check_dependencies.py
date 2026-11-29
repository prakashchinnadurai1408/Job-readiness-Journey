"""Report locally available backend dependencies without modifying the environment."""
from importlib.util import find_spec

if __name__ == "__main__":
    for name in ("fastapi", "sqlalchemy", "alembic", "pytest", "httpx", "uvicorn", "pydantic"):
        print(f"{name}: {bool(find_spec(name))}")
