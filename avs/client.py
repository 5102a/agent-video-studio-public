"""Synchronous Python client for the AVS loopback service."""

import http.client
import json
import re
import time


class StudioClient:
    def __init__(self, port=17946, *, timeout=15):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("Invalid local port")
        self.port = port
        self.timeout = timeout

    def _request(self, path, data=None, *, budget=None):
        timeout = self.timeout
        if budget is not None:
            timeout = budget if timeout is None else min(timeout, budget)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            body = json.dumps(data).encode() if data is not None else None
            conn.request("POST" if body else "GET", path, body,
                         {"Content-Type": "application/json", "X-AVS-Client": "studio"})
            response = conn.getresponse()
            result = json.loads(response.read())
            if response.status >= 400:
                raise ValueError(result["error"])
            return result
        except http.client.HTTPException as exc:
            raise OSError("Studio connection failed") from exc
        finally:
            conn.close()

    @staticmethod
    def _path(job_id):
        if not isinstance(job_id, str) or not re.fullmatch("[a-f0-9]{32}", job_id):
            raise ValueError("Invalid job ID")
        return "/api/jobs/" + job_id

    def projects(self):
        return self._request("/api/projects")

    def jobs(self):
        return self._request("/api/jobs")

    def job(self, job_id):
        return self._request(self._path(job_id))

    def submit(self, project, action, request_id):
        return self._request("/api/jobs", {"project": project, "action": action,
                                           "request_id": request_id})

    def cancel(self, job_id):
        return self._request(self._path(job_id) + "/cancel", {})

    def wait(self, job_id, timeout=300):
        """Stop polling on timeout without resubmitting or cancelling a job."""
        path = self._path(job_id)
        deadline = time.monotonic() + timeout
        while (remaining := deadline - time.monotonic()) > 0:
            job = self._request(path, budget=remaining)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if job["state"] not in ("queued", "running"):
                return job
            time.sleep(min(remaining, 0.4))
        raise TimeoutError("Wait timed out, check the same job ID")
