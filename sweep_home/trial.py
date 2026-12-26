"""Exercise the actual queue, worker and operator export using an offline fixture."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread

from . import coordinator, network, protocol
from .resources import Gates
from .session import Limits, Session
from .worker import Worker


class _Example:
    """No model or external endpoint. Charge synthetic units to a disposable ledger."""

    def count(self, request):
        if request != network.request_for(protocol.sample_task()):
            raise ValueError("Unexpected trial task.")
        return 200

    def generate(self, request):
        edit = {
            "path": "pages.py",
            "before": "items // capacity",
            "after": "(items + capacity - 1) // capacity",
            "summary": "Count the last partial page. Eleven items at ten per page now require two pages.",
            "risks": ["Assumes a positive capacity and a nonnegative item count."],
        }
        return {
            "status": "completed",
            "usage": {"input_tokens": 200, "output_tokens": 100, "total_tokens": 300},
            "output": [
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": json.dumps(edit)}],
                }
            ],
        }


class _TrialQueue(coordinator.Coordinator):
    """Only distribute the immutable built-in synthetic exercise in this disposable queue."""

    def _permit(self, db, repo):
        sample = protocol.sample_task()
        rows = db.execute("SELECT task FROM tasks")
        if repo != sample["repository"] or any(
            coordinator._decode(row["task"]) != sample for row in rows
        ):
            raise ValueError("Trial only supports the built-in synthetic sample")

    def enqueue(self, task, **options):
        if task != protocol.sample_task():
            raise ValueError("Trial only supports the built-in synthetic sample")
        return super().enqueue(task, **options)


def run_trial(log=lambda msg: None):
    with TemporaryDirectory() as temp:
        root = Path(temp)
        queue = _TrialQueue(root / "queue.sqlite3")
        queue.init()
        invite = queue.invite("demo")
        task = protocol.sample_task()
        with coordinator.Server(queue, 0) as server:
            thread = Thread(target=server.serve_forever, args=(0.02,))
            thread.start()
            try:
                worker = Worker(
                    Session(
                        f"http://127.0.0.1:{server.server_port}",
                        invite,
                        task["repository"],
                        "",
                        Limits(3000, 2000, 1),
                        root=root / "worker",
                        provider=_Example(),
                    ),
                    Gates(),
                )
                stop = Event()
                with worker.session.exclusive():
                    empty = worker.poll(stop, log)
                    queue.enqueue(task, consent=True, license_id="MIT")
                    delivered = worker.poll(stop, log)
                    capped = worker.poll(stop, log)
            finally:
                server.shutdown()
                thread.join()
        dest = root / "review"
        if queue.export(dest) != 1:
            raise ValueError("Expected one proposal in the review queue.")
        result = json.loads((dest / task["id"] / "result.json").read_bytes())
        protocol.validate_result(task, result)
        states = [empty.state, delivered.state, capped.state]
        if states != ["empty", "delivered", "limit"] or result != protocol.sample_result():
            raise ValueError("Unexpected trial result.")
        return {"stages": states, "pending_review": 1, "model_calls": 0, "external_requests": 0}
