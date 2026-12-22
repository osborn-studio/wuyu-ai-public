"""Bounded local retry pacing shared by review requests and background jobs."""
import math
import random

MAX_RETRY_DELAY_SECONDS = 300


def retry_delay(attempt, retry_after=None):
    """Equal jitter avoids both synchronized retries and near-zero retry bursts."""
    ceiling = min(MAX_RETRY_DELAY_SECONDS, 30 * 2 ** min(max(0, attempt), 4))
    try:
        suggested = float(retry_after)
        if math.isfinite(suggested) and suggested > 0:
            ceiling = min(MAX_RETRY_DELAY_SECONDS, max(ceiling, suggested))
    except (TypeError, ValueError, OverflowError):
        pass
    return random.uniform(ceiling / 2, ceiling)
