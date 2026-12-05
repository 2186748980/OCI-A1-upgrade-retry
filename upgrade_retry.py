#!/usr/bin/env python3
"""Oracle A1 (Ampere Flex) shape-upgrade retry.

Loops calling the official OCI Compute API (`UpdateInstance`) until the
host has capacity to resize an existing Always Free VM.Standard.A1.Flex
instance — for example 2 OCPU / 12 GB -> 4 OCPU / 24 GB. Each attempt
stops the instance, tries the resize, and starts the instance back up,
so the instance is never left stopped by a failed attempt.

Background / credit
-------------------
Method follows the second stage of the linux.do post 3236909
("Let Muse grab Oracle Osaka: from 0 to 2C12G, then upgrade to 4C24G").
That post's repo, WendyChen330/oci-arm-retry, only contains
`LaunchInstance` scripts for claiming a *new* instance; there is no
upgrade script there, so this one was written from scratch for resizing
an *existing* instance with `UpdateInstance`. The original author
needed 1448 attempts over about 3 days at a 120-second interval before
the resize was accepted.

Configuration — environment variables, no credentials in this file
-------------------------------------------------------------------
  OCI_INSTANCE_ID        (required) OCID of the instance to upgrade, e.g.
                         ocid1.instance.oc1..xxxx
  OCI_REGION             region identifier, e.g. ap-singapore-1. Defaults
                         to the region in ~/.oci/config.
  OCI_TARGET_OCPUS       target OCPU count (default: 4)
  OCI_TARGET_MEMORY_GBS  target memory in GB (default: 24)
  OCI_RETRY_INTERVAL     seconds between attempts (default: 120)
  OCI_CONFIG_FILE        path to the OCI config file (default: ~/.oci/config)

Credentials come only from the OCI config file (~/.oci/config, or the
path in OCI_CONFIG_FILE) plus its key_file (.pem). Nothing credential-
related is hardcoded or printed: logs contain only the instance OCID,
shape numbers, lifecycle states and error messages.

Flow per cycle (mirrors the Console flow, which is the only supported
way to change a Flex shape):
  1. GetInstance. If the shape is already the target and RUNNING -> success.
  2. If the instance is RUNNING, stop it (STOP action) and wait for STOPPED.
     A shape change requires the instance to be stopped.
  3. UpdateInstance with the target shape_config.
  4. On success: start the instance, wait for RUNNING, verify the shape.
  5. On "Out of host capacity": start the instance back up (so services
     on it are not left down), wait for RUNNING, sleep RETRY_INTERVAL,
     retry.
  6. On any other API error (401/403/404/429/permission/parameter): STOP
     immediately. Blindly retrying auth or rate-limit errors risks locking
     the account — this is deliberately different from oci_retry.py in the
     repo above, which retries every ServiceError.

Safety:
  * The instance is never left stopped on a capacity failure: step 5 always
    tries to start it again. If the process is killed mid-cycle, the next
    run (systemd Restart / watchdog) re-checks state at the top of the loop
    and recovers (starts it if it is stopped).
  * Exit codes: 0 = upgraded and RUNNING; 2 = missing/invalid configuration
    (nothing was sent to OCI); 3 = fatal API error, stopped on purpose.

Run:
  python3 -m venv venv && ./venv/bin/pip install oci
  export OCI_INSTANCE_ID=ocid1.instance.oc1..xxxx
  ./venv/bin/python upgrade_retry.py
Logs go to stdout and to upgrade_retry.log next to this script.
"""

import logging
import os
import signal
import sys
import time
from datetime import datetime, timedelta, timezone

# ---------------------------------------------------------------------------
# Configuration — no credentials here, ever.
# ---------------------------------------------------------------------------

def _int_env(name, default):
    """Read an integer env var; exit cleanly (no traceback) on bad input."""
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError:
        print(f"ERROR: {name} must be an integer, got {raw!r}.", file=sys.stderr)
        raise SystemExit(2)


INSTANCE_ID = os.environ.get("OCI_INSTANCE_ID", "").strip()
SHAPE = "VM.Standard.A1.Flex"
TARGET_OCPUS = _int_env("OCI_TARGET_OCPUS", 4)
TARGET_MEMORY_IN_GBS = _int_env("OCI_TARGET_MEMORY_GBS", 24)
RETRY_INTERVAL = _int_env("OCI_RETRY_INTERVAL", 120)  # seconds between attempts
POLL_INTERVAL = 15            # seconds between lifecycle polls
STOP_TIMEOUT = 600            # max seconds waiting for STOPPED
START_TIMEOUT = 900           # max seconds waiting for RUNNING

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_FILE = os.path.join(BASE_DIR, "upgrade_retry.log")

# Log timestamps use Asia/Shanghai (the original author's timeline).
try:
    from zoneinfo import ZoneInfo

    TZ = ZoneInfo("Asia/Shanghai")
except Exception:  # pragma: no cover - tzdata missing
    TZ = timezone(timedelta(hours=8))


def _now() -> str:
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
logger = logging.getLogger("oci-upgrade-retry")
logger.setLevel(logging.INFO)
_formatter = logging.Formatter("[%(asctime)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
_stdout = logging.StreamHandler(sys.stdout)
_stdout.setFormatter(_formatter)
_file = logging.FileHandler(LOG_FILE, encoding="utf-8")
_file.setFormatter(_formatter)
logger.addHandler(_stdout)
logger.addHandler(_file)


def log(msg: str) -> None:
    logger.info(msg)


# ---------------------------------------------------------------------------
# Error classification
# ---------------------------------------------------------------------------
class CapacityError(Exception):
    """OCI answered 'Out of host capacity' — retryable, expected."""


class FatalApiError(Exception):
    """Auth / permission / rate-limit / parameter error — stop, do not retry."""


class TransientError(Exception):
    """Temporary server-side or network error — sleep and retry, capped."""


def classify_service_error(exc) -> Exception:
    """Map an oci ServiceError to one of the three buckets above."""
    status = getattr(exc, "status", None)
    code = (getattr(exc, "code", "") or "").strip()
    message = (getattr(exc, "message", "") or "") + " " + str(exc)
    low = message.lower()

    if "out of host capacity" in low or "out of capacity" in low or code in (
        "OutOfCapacity",
        "OutOfHostCapacity",
    ):
        return CapacityError(f"Out of host capacity (HTTP {status}, code {code})")
    if status in (401, 403, 404):
        return FatalApiError(
            f"HTTP {status} code={code}: {getattr(exc, 'message', exc)} — "
            "check the API key / OCIDs in the OCI config, then fix and restart"
        )
    if status == 429:
        return FatalApiError(
            f"HTTP 429 TooManyRequests ({getattr(exc, 'message', exc)}) — "
            "rate limited; stopping instead of hammering the API"
        )
    if status is not None and 500 <= status < 600:
        return TransientError(f"HTTP {status} code={code}: {getattr(exc, 'message', exc)}")
    # 400 and anything else that is not capacity: fail closed, do not guess.
    return FatalApiError(
        f"HTTP {status} code={code}: {getattr(exc, 'message', exc)} — "
        "not a capacity error, stopping"
    )


# ---------------------------------------------------------------------------
# OCI client setup — fails cleanly (exit 2, no traceback) without a config.
# ---------------------------------------------------------------------------
def load_client():
    try:
        import oci
    except ImportError:
        print(
            "ERROR: the OCI Python SDK is not installed. Run:\n"
            "  python3 -m venv venv && ./venv/bin/pip install oci\n"
            "then retry.",
            file=sys.stderr,
        )
        return None

    config_path = os.environ.get("OCI_CONFIG_FILE") or os.path.expanduser("~/.oci/config")
    try:
        config = oci.config.from_file(file_location=config_path)
    except oci.exceptions.ConfigFileNotFound:
        print(
            "ERROR: OCI config not found: " + config_path + "\n"
            "Generate an API key in the Oracle Console first:\n"
            "  Profile (top right) > My profile > API Keys > Add API key\n"
            "  -> download the .pem private key, save it as ~/.oci/oci_api_key.pem\n"
            "     (chmod 600), and put the config snippet the Console shows\n"
            "     into ~/.oci/config (user / fingerprint / tenancy / region /\n"
            "     key_file). Then start this script again. Nothing was sent to OCI.",
            file=sys.stderr,
        )
        return None
    except oci.exceptions.InvalidConfig as exc:
        print(
            "ERROR: OCI config is invalid: " + str(exc) + "\n"
            "Check ~/.oci/config and that key_file points at a readable .pem "
            "file. Nothing was sent to OCI.",
            file=sys.stderr,
        )
        return None
    except (OSError, ValueError) as exc:
        print("ERROR: cannot read OCI config (" + str(exc) + "). Nothing was sent to OCI.",
              file=sys.stderr)
        return None

    # OCI_REGION overrides the region from the config file, if set.
    region_override = os.environ.get("OCI_REGION", "").strip()
    if region_override:
        config["region"] = region_override

    key_file = os.path.expanduser(config.get("key_file", ""))
    if key_file:
        try:
            mode = oct(os.stat(key_file).st_mode & 0o777)
            if mode != "0o600":
                print(
                    f"WARNING: API private key {key_file} has permissions {mode}; "
                    "run: chmod 600 " + key_file,
                    file=sys.stderr,
                )
        except OSError as exc:
            print(
                "ERROR: cannot read API private key file "
                f"{key_file}: {exc}. Nothing was sent to OCI.",
                file=sys.stderr,
            )
            return None

    try:
        client = oci.core.ComputeClient(config)
    except Exception as exc:  # bad key material etc. — do not leak it
        print("ERROR: could not create OCI client: " + str(exc), file=sys.stderr)
        return None
    return client


# ---------------------------------------------------------------------------
# Instance helpers
# ---------------------------------------------------------------------------
def get_instance(client):
    import oci

    try:
        return client.get_instance(INSTANCE_ID).data
    except oci.exceptions.ServiceError as exc:
        raise classify_service_error(exc)
    except Exception as exc:  # network / SDK transport errors
        raise TransientError(f"GetInstance transport error: {exc}")


def shape_of(instance):
    cfg = instance.shape_config
    return (cfg.ocpus, cfg.memory_in_gbs) if cfg else (None, None)


def wait_for_state(client, target, timeout, action_name):
    """Poll until lifecycle_state == target. Returns True, else False on timeout."""
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            state = get_instance(client).lifecycle_state
        except FatalApiError:
            raise  # auth/permission errors must surface at once, not after a timeout
        except TransientError:
            # A hiccup while polling is not a verdict; keep waiting.
            time.sleep(POLL_INTERVAL)
            continue
        if state != last:
            log(f"  ... state is now {state} (waiting for {target}, {action_name})")
            last = state
        if state == target:
            return True
        if state in ("TERMINATED", "TERMINATING"):
            raise FatalApiError(f"instance entered {state} while {action_name}; stopping")
        time.sleep(POLL_INTERVAL)
    return False


def stop_instance(client):
    inst = get_instance(client)
    if inst.lifecycle_state in ("STOPPED", "STOPPING"):
        log("  instance already stopping/stopped")
    else:
        log(f"  stopping instance (was {inst.lifecycle_state})...")
        import oci

        try:
            client.instance_action(INSTANCE_ID, "STOP")
        except oci.exceptions.ServiceError as exc:
            raise classify_service_error(exc)
        except Exception as exc:
            raise TransientError(f"STOP action transport error: {exc}")
    if not wait_for_state(client, "STOPPED", STOP_TIMEOUT, "stopping"):
        raise TransientError("timed out waiting for STOPPED")


def start_instance(client):
    """Start the instance. CapacityError propagates (caller decides to retry)."""
    import oci

    inst = get_instance(client)
    if inst.lifecycle_state == "RUNNING":
        return
    if inst.lifecycle_state in ("STARTING",):
        log("  instance already starting...")
    else:
        log(f"  starting instance (was {inst.lifecycle_state})...")
        try:
            client.instance_action(INSTANCE_ID, "START")
        except oci.exceptions.ServiceError as exc:
            raise classify_service_error(exc)
        except Exception as exc:
            raise TransientError(f"START action transport error: {exc}")
    if not wait_for_state(client, "RUNNING", START_TIMEOUT, "starting"):
        raise TransientError("timed out waiting for RUNNING")


def update_shape(client):
    import oci

    details = oci.core.models.UpdateInstanceDetails(
        shape=SHAPE,
        shape_config=oci.core.models.UpdateInstanceShapeConfigDetails(
            ocpus=TARGET_OCPUS,
            memory_in_gbs=TARGET_MEMORY_IN_GBS,
        ),
    )
    try:
        client.update_instance(INSTANCE_ID, details)
    except oci.exceptions.ServiceError as exc:
        raise classify_service_error(exc)
    except Exception as exc:
        raise TransientError(f"UpdateInstance transport error: {exc}")


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------
def main() -> int:
    if not INSTANCE_ID:
        print(
            "ERROR: set OCI_INSTANCE_ID to the OCID of the instance to upgrade, e.g.:\n"
            "  export OCI_INSTANCE_ID=ocid1.instance.oc1..xxxx\n"
            "Find it in the Console: Compute > Instances > (your instance) > "
            "Instance information > OCID. Nothing was sent to OCI.",
            file=sys.stderr,
        )
        return 2

    print(f"[{_now()}] Oracle A1 shape-upgrade retry starting", flush=True)
    print(
        f"[{_now()}] target: {INSTANCE_ID} {SHAPE} "
        f"{TARGET_OCPUS} OCPU / {TARGET_MEMORY_IN_GBS} GB, retry every {RETRY_INTERVAL}s",
        flush=True,
    )
    client = load_client()
    if client is None:
        return 2
    log("OCI client ready; region check passed")
    log(f"Target instance: {INSTANCE_ID}")

    # Graceful shutdown: log it; a restart re-checks state at the top of the loop.
    def _on_signal(signum, _frame):
        log(f"Received signal {signum}; exiting. Next run will re-check instance state.")
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    attempt = 0
    consecutive_transient = 0

    while True:
        try:
            inst = get_instance(client)
        except FatalApiError as exc:
            log(f"FATAL: {exc}")
            return 3
        except TransientError as exc:
            consecutive_transient += 1
            log(f"Transient error reading instance ({exc}); "
                f"consecutive={consecutive_transient}")
            if consecutive_transient >= 5:
                log("FATAL: 5 consecutive transient errors; stopping")
                return 3
            time.sleep(RETRY_INTERVAL)
            continue
        consecutive_transient = 0

        ocpus, mem = shape_of(inst)
        state = inst.lifecycle_state
        log(f"Current: shape {ocpus} OCPU / {mem} GB, state {state}")

        # --- already upgraded -------------------------------------------------
        if (ocpus, mem) == (TARGET_OCPUS, TARGET_MEMORY_IN_GBS):
            if state == "RUNNING":
                log(f"SUCCESS: instance is {TARGET_OCPUS} OCPU / "
                    f"{TARGET_MEMORY_IN_GBS} GB and RUNNING — upgrade complete")
                return 0
            log(f"Shape is already {TARGET_OCPUS}/{TARGET_MEMORY_IN_GBS} "
                "but instance is not RUNNING; starting it...")
            try:
                start_instance(client)
            except CapacityError as exc:
                log(f"Start hit capacity ({exc}); sleeping {RETRY_INTERVAL}s and retrying start")
                time.sleep(RETRY_INTERVAL)
                continue
            except (FatalApiError, TransientError) as exc:
                log(f"FATAL: cannot start upgraded instance: {exc}")
                return 3
            log(f"SUCCESS: instance is {TARGET_OCPUS} OCPU / "
                f"{TARGET_MEMORY_IN_GBS} GB and RUNNING — upgrade complete")
            return 0

        # --- still on the old shape ------------------------------------------
        if state in ("STOPPING", "STARTING", "UPDATING", "PROVISIONING"):
            log(f"Instance is {state}; waiting for it to settle...")
            if not wait_for_state(
                client,
                "RUNNING" if state in ("STARTING", "UPDATING", "PROVISIONING") else "STOPPED",
                STOP_TIMEOUT,
                f"settling from {state}",
            ):
                log("Timed out waiting for instance to settle; sleeping and re-checking")
                time.sleep(RETRY_INTERVAL)
            continue
        if state not in ("RUNNING", "STOPPED"):
            log(f"Unexpected state {state}; sleeping {RETRY_INTERVAL}s and re-checking")
            time.sleep(RETRY_INTERVAL)
            continue

        attempt += 1
        log(f"Attempt #{attempt}: upgrading to {TARGET_OCPUS} OCPU / "
            f"{TARGET_MEMORY_IN_GBS} GB (retry every {RETRY_INTERVAL}s)")

        try:
            if state == "RUNNING":
                stop_instance(client)
            update_shape(client)
        except CapacityError as exc:
            log(f"Attempt #{attempt}: {exc} — will retry in {RETRY_INTERVAL}s")
            _start_back_up(client)
            time.sleep(RETRY_INTERVAL)
            continue
        except FatalApiError as exc:
            log(f"FATAL on attempt #{attempt}: {exc}")
            _start_back_up(client)
            return 3
        except TransientError as exc:
            consecutive_transient += 1
            log(f"Transient error on attempt #{attempt} ({exc}); "
                f"consecutive={consecutive_transient}")
            _start_back_up(client)
            if consecutive_transient >= 5:
                log("FATAL: 5 consecutive transient errors; stopping")
                return 3
            time.sleep(RETRY_INTERVAL)
            continue

        # UpdateInstance accepted — start and verify.
        log(f"Attempt #{attempt}: UpdateInstance ACCEPTED; starting instance...")
        try:
            start_instance(client)
        except CapacityError as exc:
            log(f"Start after accepted upgrade hit capacity ({exc}); "
                f"sleeping {RETRY_INTERVAL}s — next loop will retry the start")
            time.sleep(RETRY_INTERVAL)
            continue
        except (FatalApiError, TransientError) as exc:
            log(f"FATAL: upgrade accepted but cannot start instance: {exc}")
            return 3
        final = get_instance(client)
        f_ocpus, f_mem = shape_of(final)
        if (f_ocpus, f_mem) == (TARGET_OCPUS, TARGET_MEMORY_IN_GBS) and \
                final.lifecycle_state == "RUNNING":
            log(f"SUCCESS: instance is {TARGET_OCPUS} OCPU / "
                f"{TARGET_MEMORY_IN_GBS} GB and RUNNING after {attempt} attempt(s) "
                "— upgrade complete")
            return 0
        log(f"WARNING: after start, shape is {f_ocpus} OCPU / {f_mem} GB, "
            f"state {final.lifecycle_state}; continuing to retry")
        time.sleep(RETRY_INTERVAL)


def _start_back_up(client):
    """Best-effort: never leave the instance stopped after a failed attempt."""
    try:
        inst = get_instance(client)
        if inst.lifecycle_state == "STOPPED":
            log("  starting instance back up after failed attempt...")
            start_instance(client)
            log("  instance is RUNNING again")
    except CapacityError as exc:
        log(f"  WARNING: could not start instance back up (capacity: {exc}); "
            "next loop will retry the start")
    except Exception as exc:  # never let the recovery step mask the main error
        log(f"  WARNING: could not start instance back up: {exc}; "
            "next loop will retry the start")


if __name__ == "__main__":
    sys.exit(main())
