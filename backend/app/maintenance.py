"""Background housekeeping in the API process: check unfinished payments, expire unpaid bookings, retry refunds,
queue show reminders and deliver (or retry) queued emails."""
import logging
import threading

from app.config import settings

logger = logging.getLogger(__name__)


def run_once() -> None:
    from app.mail import deliver_due
    from app.notifications import queue_due_reminders
    from app.payments import process_refunds, reconcile_payments
    from app.queue import sweep_local
    # Order matters: a payment that did succeed must confirm its booking before the sweep expires it.
    # Emails go last: they pick up everything the earlier steps queued, plus retries that are due.
    for step in (reconcile_payments, sweep_local, process_refunds, queue_due_reminders, deliver_due):
        try:
            step()
        except Exception:
            logger.exception("Maintenance step %s failed", step.__name__)


class Maintenance:
    def __init__(self, interval: int):
        self.interval = interval
        self._stop = threading.Event()
        self._thread = None

    def start(self) -> None:
        if self.interval <= 0:
            return
        self._thread = threading.Thread(target=self._loop, name="cinebook-maintenance", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            run_once()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=30)


def start_maintenance() -> Maintenance:
    worker = Maintenance(settings.maintenance_interval_seconds)
    worker.start()
    return worker
