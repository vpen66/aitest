"""同一临时应用内测试两套独立 worker 的调度和账号守卫。"""

import json
import os
from pathlib import Path
import subprocess

import yaml


def verify_workers(cli, home, origin, env, close_browser):
    workers = []
    try:
        for role in ["maker", "reviewer"]:
            profile = home / role
            isolated = {**env, "AITEST_HOME": os.fspath(profile)}
            target = origin + "/bench?role=" + role
            subprocess.run(
                [cli, "chrome", "--profile", profile / "chrome", "--port", "0", "--url", target],
                env=isolated,
                timeout=25,
                check=True,
                stdout=subprocess.PIPE,
            )
            endpoint = json.loads((profile / "session.json").read_text())["endpoint"]
            workers.append(
                {"scope": role, "endpoint": endpoint, "match": target, "guard": {"text": "role-" + role}}
            )
            subprocess.run(
                [cli, "attach", "--match", target, "--endpoint", endpoint],
                env=isolated,
                check=True,
                timeout=10,
                capture_output=True,
            )
        specs = home / "workers.yaml"
        specs.write_text(yaml.safe_dump({"workers": workers}))
        read = {
            "source": "workflow",
            "steps": [{"api": {"base": origin, "path": "/record", "expect_json": {"amount": {"equals": 10}}}}],
        }
        cases = {
            "first": {**read, "parallel": True},
            "second": {**read, "parallel": True},
            "maker": {**read, "role": "maker", "depends_on": ["first", "second"]},
            "review": {**read, "role": "reviewer", "depends_on": ["maker"], "min_level": 5},
        }
        plan = home / "roles.yaml"
        plan.write_text(yaml.safe_dump({"feature": "worker guards", "scenarios": cases}))
        cmd = [cli, "execute", plan, "--out", home / "worker-reports", "--workers", specs]
        result = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=25)
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)
        directory = Path(json.loads(result.stdout)["directory"])
        rows = json.loads((directory / "quality.json").read_text())["cases"]
        assert {r["worker"] for r in rows if r["id"] in ("first", "second")} == {"maker", "reviewer"}
        assert next(r for r in rows if r["id"] == "review")["level"] == 5
        workers[1]["guard"]["text"] = "missing-identity"
        specs.write_text(yaml.safe_dump({"workers": workers}))
        result = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=25)
        assert result.returncode == 1 and json.loads(result.stdout)["total"]["blocked"] == 4, result
        print("workers: parallel 2, cross-role 2, wrong identity blocked 4", flush=True)
    finally:
        for worker in workers:
            close_browser(worker["endpoint"])
