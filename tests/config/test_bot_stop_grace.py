"""A container stop must give the bot time to run its shutdown code.

BotRunner.stop() can take about 10 s (Pub/Sub 5 s + reconcile 5 s), as long as
Docker waits by default. The signal must also reach uvicorn: `sh -c "uvicorn"`
kept it in the shell, so the shutdown code never ran and Docker killed the bot.
"""
import json
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SERVICES = yaml.safe_load(
    (ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8"))["services"]
BOTS = ["efloud-bot", "efloud-bot-long", "efloud-bot-scalp", "efloud-bot-demo"]


def test_every_autohealed_service_is_checked():
    assert {n for n, s in SERVICES.items() if "autoheal=true" in s.get("labels", [])} == set(BOTS)


@pytest.mark.parametrize("name", BOTS)
def test_bot_gets_30_seconds_to_stop(name):
    assert SERVICES[name].get("stop_grace_period") == "30s"
    # autoheal restarts through the Docker API with its own timeout (default 10 s)
    assert "autoheal.stop.timeout=30" in SERVICES[name]["labels"]


def test_autoheal_waits_longer_than_the_stop():
    env = dict(e.split("=", 1) for e in SERVICES["autoheal"]["environment"])
    assert int(env.get("CURL_TIMEOUT", 30)) > 30


def test_the_stop_signal_reaches_uvicorn():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    shell, flag, command = json.loads(re.findall(r"^CMD (\[.*\])$", dockerfile, re.M)[-1])
    assert (shell, flag) == ("sh", "-c")
    assert command.startswith("exec uvicorn ")
    # A stuck /ws/chart relay or slow request must not hold up BotRunner.stop().
    assert "--timeout-graceful-shutdown 5 " in command


@pytest.mark.parametrize("name", BOTS)
def test_uvicorn_stays_pid_1(name):
    """uvicorn re-sends itself SIGTERM at the end. Only PID 1 ignores it; under an
    init process it dies at once, even while an entry still waits for its SL."""
    assert SERVICES[name].get("init") is False      # also overrides a daemon-wide init
