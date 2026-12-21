import os


class Config:
    """Configuration de l'application, lue depuis les variables d'environnement."""

    SECRET_KEY = os.getenv("SECRET_KEY", "dev")
    MONGO_URI = os.getenv("MONGO_URI", "mongodb://mongodb:27017/logops")
    REDIS_HOST = os.getenv("REDIS_HOST", "redis")
    REDIS_PORT = int(os.getenv("REDIS_PORT", "6379"))
    ELASTICSEARCH_URL = os.getenv("ELASTICSEARCH_URL", "http://elasticsearch:9200")
    SERVICE_TIMEOUT_S = float(os.getenv("SERVICE_TIMEOUT_S", "2"))
    STARTUP_CHECK = os.getenv("STARTUP_CHECK", "1") != "0"
    MAX_UPLOAD_MB = float(os.getenv("MAX_UPLOAD_MB", "100"))
    STAGING_DIR = os.getenv("STAGING_DIR", "/data/incoming/staging")
    UPLOADS_DIR = os.getenv("UPLOADS_DIR", "/data/incoming/uploads")
    STAGING_TTL_HOURS = float(os.getenv("STAGING_TTL_HOURS", "24"))
    ES_LOGS_INDEX = os.getenv("ES_LOGS_INDEX", "logs-ecommerce-2*")
    ES_ERRORS_INDEX = os.getenv("ES_ERRORS_INDEX", "logs-ecommerce-errors-*")
    STALL_SECONDS = float(os.getenv("STALL_SECONDS", "30"))
    CACHE_SEARCH_TTL = int(os.getenv("CACHE_SEARCH_TTL", "60"))
    CACHE_STATS_TTL = int(os.getenv("CACHE_STATS_TTL", "30"))
    RATE_LIMIT_PER_MINUTE = int(os.getenv("RATE_LIMIT_PER_MINUTE", "120"))  # 0 : pas de limite
    REDIS_COOLDOWN_S = float(os.getenv("REDIS_COOLDOWN_S", "10"))
