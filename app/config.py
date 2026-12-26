import os

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://tomato:tomato@localhost:5432/tomato")
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
JWT_SECRET = os.getenv("JWT_SECRET", "")
WEBHOOK_SECRET = os.getenv("PAYMENT_WEBHOOK_SECRET", "whsec_aiopen_r2_test")
EVAL = os.getenv("ENABLE_EVAL_ACTORS", "false").lower() == "true"
RUN_WORKER = os.getenv("RUN_WORKER", "true").lower() == "true"
RADIUS_KM = float(os.getenv("DISPATCH_RADIUS_KM", "5"))
OFFER_SECONDS = 30
OFFLINE_SECONDS = 60
WORKERS = int(os.getenv("DISPATCH_WORKERS", "4"))
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
ADMIN_TOKEN = os.getenv("ADMIN_BOOTSTRAP_TOKEN", "")
