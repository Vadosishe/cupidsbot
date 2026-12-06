import os
import sys
import logging

# Ensure project root is in sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from redis import Redis
from rq import Worker, Queue, Connection
from app.config import REDIS_URL

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger("rq.worker")

def main():
    logger.info(f"Connecting to Redis at {REDIS_URL}...")
    try:
        conn = Redis.from_url(REDIS_URL)
        # Verify connection
        conn.ping()
        logger.info("Connected to Redis successfully.")
    except Exception as e:
        logger.error(f"Failed to connect to Redis: {e}")
        sys.exit(1)

    with Connection(conn):
        worker = Worker([Queue('default')])
        worker.work()

if __name__ == '__main__':
    main()
