import logging

log = logging.getLogger(__name__)


class Repo:
    def __init__(self, backend):
        self.backend = backend

    def save(self, item):
        try:
            self.backend.write(item.key, item.to_json())
        except Exception:
            log.debug("write failed for %s", item.key)
        return True
