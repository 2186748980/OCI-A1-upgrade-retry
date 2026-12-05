#!/usr/bin/env python3
"""Oracle A1 (Ampere Flex) get-or-create retry.

Two cases, one script:

  * No instance yet  -> create a new Always Free VM.Standard.A1.Flex
    instance directly at the target shape (default 4 OCPU / 24 GB) with
    `LaunchInstance`, retrying on "Out of host capacity" until the host
    accepts it.
  * An instance already exists (2 OCPU / 12 GB) -> upgrade it to the
    target shape with `UpdateInstance`. Each attempt stops the instance,
    tries the resize, and starts the instance back up, so the instance
    is never left stopped by a failed attempt.

Which case applies is decided by discovery, in order:

  1. `OCI_INSTANCE_ID` is set: `GetInstance` on that OCID. Found ->
     upgrade path. 404 NotFound -> create path. Already at the target
     shape and RUNNING -> success, exit 0.
  2. `OCI_INSTANCE_ID` is not set: list instances in the tenancy and
     look for one whose display name is `OCI_INSTANCE_NAME` (default
     "arm-server"). Exactly one match -> upgrade path. No match ->
     create path. More than one match -> exit 2: set `OCI_INSTANCE_ID`
     to disambiguate.

Background / credit
-------------------
Method follows the linux.do post 3236909 ("Let Muse grab Oracle Osaka:
from 0 to 2C12G, then upgrade to 4C24G"). That post's repo,
WendyChen330/oci-arm-retry, contains `LaunchInstance` scripts for
claiming a *new* instance (the create path here follows the same
approach: auto-create a VCN/subnet/internet gateway if missing, pick
the newest Ubuntu image, inject an SSH public key) and describes a
second stage that loops `UpdateInstance` to resize an *existing*
instance (the upgrade path here). The original author needed 1448
attempts over about 3 days at a 120-second interval before the resize
was accepted.

Configuration — environment variables, no credentials in this file
-------------------------------------------------------------------
  OCI_INSTANCE_ID        OCID of an existing instance to upgrade. Optional:
                         if unset, the script finds an instance by name,
                         or creates one if there is none.
  OCI_INSTANCE_NAME      display name for discovery and for a new instance
                         (default: "arm-server")
  OCI_REGION             region identifier, e.g. ap-singapore-1. Defaults
                         to the region in ~/.oci/config.
  OCI_TARGET_OCPUS       target OCPU count (default: 4)
  OCI_TARGET_MEMORY_GBS  target memory in GB (default: 24)
  OCI_RETRY_INTERVAL     seconds between attempts (default: 120)
  OCI_CONFIG_FILE        path to the OCI config file (default: ~/.oci/config)
  OCI_BOOT_VOLUME_SIZE_IN_GBS
                         boot volume size for a *new* instance in GB
                         (default: 100; Always Free allows 200 GB total)
  OCI_UBUNTU_VERSION     Ubuntu version for a *new* instance
                         (default: "24.04")
  OCI_SSH_PUBLIC_KEY_FILE
                         path to the SSH public key (.pub) installed on a
                         *new* instance (default: ~/.oci/ssh-key.pub)
  OCI_SSH_PUBLIC_KEY     raw SSH public key text (takes priority over the
                         file). Either this or the file must be present
                         for the create path; the script never creates an
                         instance without an SSH key and never generates
                         a key silently. The config file's
                         ssh_public_key_file is also honoured if neither
                         env var is set.

Credentials come only from the OCI config file (~/.oci/config, or the
path in OCI_CONFIG_FILE) plus its key_file (.pem). Nothing credential-
related is hardcoded or printed: logs contain only instance OCIDs,
shape numbers, lifecycle states and error messages.

Flow — upgrade path (mirrors the Console flow, which is the only
supported way to change a Flex shape):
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

Flow — create path:
  1. Check the SSH public key first. Missing -> exit 2, nothing is
     created in OCI.
  2. Reuse the VCN "arm-vcn" / subnet "arm-subnet" if they exist, else
     create them (with an internet gateway, a 0.0.0.0/0 route and
     ingress 22/80/443). Pick the first availability domain and the
     newest Canonical Ubuntu image for the target shape.
  3. LaunchInstance at the target shape. On "Out of host capacity",
     sleep RETRY_INTERVAL and retry. On any other API error: STOP
     immediately (exit 3), same fatal rule as the upgrade path.
  4. Once accepted: wait for RUNNING, verify the shape, log SUCCESS
     with the new instance OCID and public IP. The create path never
     deletes or modifies any existing instance.

Safety:
  * The instance is never left stopped on a capacity failure: step 5 of
    the upgrade path always tries to start it again. If the process is
    killed mid-cycle, the next run (systemd Restart / watchdog) re-checks
    state at the top of the loop and recovers (starts it if it is stopped).
  * If the process is killed after a create was accepted but before it
    was verified, re-running the script finds the new instance by name
    (discovery step 2) and finishes the verification / upgrade from there
    instead of creating a second instance.
  * Exit codes: 0 = target shape and RUNNING; 2 = missing/invalid
    configuration (nothing was sent to OCI, or nothing was created);
    3 = fatal API error, stopped on purpose.

Run:
  python3 -m venv venv && ./venv/bin/pip install oci
  export OCI_INSTANCE_NAME=arm-server          # optional, default arm-server
  export OCI_SSH_PUBLIC_KEY_FILE=~/.oci/ssh-key.pub   # create path only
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
INSTANCE_NAME = os.environ.get("OCI_INSTANCE_NAME", "").strip() or "arm-server"
SHAPE = "VM.Standard.A1.Flex"
TARGET_OCPUS = _int_env("OCI_TARGET_OCPUS", 4)
TARGET_MEMORY_IN_GBS = _int_env("OCI_TARGET_MEMORY_GBS", 24)
RETRY_INTERVAL = _int_env("OCI_RETRY_INTERVAL", 120)  # seconds between attempts
BOOT_VOLUME_SIZE_IN_GBS = _int_env("OCI_BOOT_VOLUME_SIZE_IN_GBS", 100)
UBUNTU_VERSION = os.environ.get("OCI_UBUNTU_VERSION", "").strip() or "24.04"
POLL_INTERVAL = 15            # seconds between lifecycle polls
STOP_TIMEOUT = 600            # max seconds waiting for STOPPED
START_TIMEOUT = 900           # max seconds waiting for RUNNING
CREATE_TIMEOUT = 900          # max seconds waiting for a new instance to boot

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


class ConfigError(Exception):
    """Missing/invalid local configuration — exit 2, nothing sent to OCI."""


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
# Returns (compute_client, config) so callers can also reach the tenancy
# (compartment) and the config's ssh_public_key_file.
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
    return client, config


def load_ssh_public_key(config):
    """SSH public key for the create path, or None (with an error printed).

    Priority: OCI_SSH_PUBLIC_KEY (raw text) > OCI_SSH_PUBLIC_KEY_FILE >
    the config file's ssh_public_key_file > ~/.oci/ssh-key.pub.
    A private key is never accepted as the public key.
    """
    raw = os.environ.get("OCI_SSH_PUBLIC_KEY", "").strip()
    if raw:
        if "PRIVATE KEY" in raw:
            print(
                "ERROR: OCI_SSH_PUBLIC_KEY holds a private key. Put the .pub "
                "contents (starting with ssh-rsa / ssh-ed25519) there instead.",
                file=sys.stderr,
            )
            return None
        return raw

    path = (
        os.environ.get("OCI_SSH_PUBLIC_KEY_FILE", "").strip()
        or (config.get("ssh_public_key_file", "") or "").strip()
        or "~/.oci/ssh-key.pub"
    )
    path = os.path.expanduser(path)
    try:
        with open(path, encoding="utf-8-sig") as f:  # utf-8-sig strips a BOM
            key = f.read().strip()
    except OSError:
        print(
            "ERROR: no SSH public key found for creating an instance.\n"
            "  Checked (in order): OCI_SSH_PUBLIC_KEY, "
            "OCI_SSH_PUBLIC_KEY_FILE, ssh_public_key_file in ~/.oci/config, "
            "~/.oci/ssh-key.pub.\n"
            "Generate one (ssh-keygen -t ed25519) and set e.g.:\n"
            "  export OCI_SSH_PUBLIC_KEY_FILE=~/.oci/ssh-key.pub\n"
            "An instance is never created without an SSH key, and no key is "
            "generated silently. Nothing was created in OCI.",
            file=sys.stderr,
        )
        return None
    if not key:
        print(f"ERROR: SSH public key file is empty: {path}", file=sys.stderr)
        return None
    if "PRIVATE KEY" in key:
        print(
            f"ERROR: {path} is a private key. Point OCI_SSH_PUBLIC_KEY_FILE at "
            "your .pub file instead.",
            file=sys.stderr,
        )
        return None
    return key

# ---------------------------------------------------------------------------
# Instance helpers (upgrade path)
# ---------------------------------------------------------------------------
def get_instance(client, instance_id=None):
    """Get one instance; defaults to the resolved target in INSTANCE_ID."""
    import oci

    target = instance_id or INSTANCE_ID
    try:
        return client.get_instance(target).data
    except oci.exceptions.ServiceError as exc:
        raise classify_service_error(exc)
    except Exception as exc:  # network / SDK transport errors
        raise TransientError(f"GetInstance transport error: {exc}")


def try_get_instance(client, instance_id):
    """Get one instance, or None if it does not exist (404).

    Other errors are raised, classified like everywhere else.
    """
    import oci

    try:
        return client.get_instance(instance_id).data
    except oci.exceptions.ServiceError as exc:
        if getattr(exc, "status", None) == 404:
            return None
        raise classify_service_error(exc)
    except Exception as exc:
        raise TransientError(f"GetInstance transport error: {exc}")


def list_instances_by_name(client, compartment_id, name):
    """Instances in the compartment with the given display name.

    TERMINATED / TERMINATING ones are ignored — they are not candidates
    for upgrade or a reason to skip creating.
    """
    import oci

    try:
        found = client.list_instances(
            compartment_id, display_name=name
        ).data
    except oci.exceptions.ServiceError as exc:
        raise classify_service_error(exc)
    except Exception as exc:
        raise TransientError(f"ListInstances transport error: {exc}")
    return [
        i for i in found
        if i.lifecycle_state not in ("TERMINATED", "TERMINATING")
    ]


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
# Create-path helpers (adapted from the LaunchInstance approach in
# WendyChen330/oci-arm-retry's oci_retry.py — same API calls, written to
# this script's error handling: capacity retries, everything else fatal)
# ---------------------------------------------------------------------------
def get_availability_domain(config, compartment_id):
    import oci

    identity = oci.identity.IdentityClient(config)
    try:
        ads = identity.list_availability_domains(compartment_id).data
    except oci.exceptions.ServiceError as exc:
        raise classify_service_error(exc)
    except Exception as exc:
        raise TransientError(f"ListAvailabilityDomains transport error: {exc}")
    if not ads:
        raise FatalApiError("no availability domain found in this region")
    return ads[0].name


def get_ubuntu_image(client, compartment_id):
    import oci

    try:
        images = client.list_images(
            compartment_id,
            operating_system="Canonical Ubuntu",
            operating_system_version=UBUNTU_VERSION,
            shape=SHAPE,
            sort_by="TIMECREATED",
            sort_order="DESC",
        ).data
    except oci.exceptions.ServiceError as exc:
        raise classify_service_error(exc)
    except Exception as exc:
        raise TransientError(f"ListImages transport error: {exc}")
    if not images:
        raise FatalApiError(
            f"Ubuntu {UBUNTU_VERSION} image for {SHAPE} not found in this region"
        )
    return images[0].id


def ensure_network(config, compartment_id):
    """Reuse VCN "arm-vcn" / subnet "arm-subnet", or create them.

    A brand-new VCN also gets an internet gateway, a 0.0.0.0/0 route and
    ingress 22/80/443. An existing VCN is used as-is and never modified.
    Returns the subnet OCID.
    """
    import oci

    network = oci.core.VirtualNetworkClient(config)
    retry = oci.retry.DEFAULT_RETRY_STRATEGY  # read-only lookups only

    try:
        vcns = network.list_vcns(
            compartment_id, display_name="arm-vcn", retry_strategy=retry
        ).data
    except oci.exceptions.ServiceError as exc:
        raise classify_service_error(exc)
    except Exception as exc:
        raise TransientError(f"ListVcns transport error: {exc}")

    if vcns:
        vcn = vcns[0]
        log(f"  using existing VCN arm-vcn ({vcn.id})")
    else:
        log("  creating VCN arm-vcn (10.0.0.0/16)...")
        try:
            vcn = network.create_vcn(
                oci.core.models.CreateVcnDetails(
                    compartment_id=compartment_id,
                    display_name="arm-vcn",
                    cidr_block="10.0.0.0/16",
                )
            ).data
            ig = network.create_internet_gateway(
                oci.core.models.CreateInternetGatewayDetails(
                    compartment_id=compartment_id,
                    vcn_id=vcn.id,
                    display_name="arm-ig",
                    is_enabled=True,
                )
            ).data
            network.update_route_table(
                vcn.default_route_table_id,
                oci.core.models.UpdateRouteTableDetails(
                    route_rules=[
                        oci.core.models.RouteRule(
                            destination="0.0.0.0/0",
                            network_entity_id=ig.id,
                        )
                    ]
                ),
            )
            security_lists = network.list_security_lists(
                compartment_id, vcn_id=vcn.id, retry_strategy=retry
            ).data
            if security_lists:
                network.update_security_list(
                    security_lists[0].id,
                    oci.core.models.UpdateSecurityListDetails(
                        ingress_security_rules=[
                            oci.core.models.IngressSecurityRule(
                                protocol="6",
                                source="0.0.0.0/0",
                                tcp_options=oci.core.models.TcpOptions(
                                    destination_port_range=oci.core.models.PortRange(
                                        min=port, max=port
                                    )
                                ),
                            )
                            for port in (22, 80, 443)
                        ],
                        egress_security_rules=security_lists[0].egress_security_rules,
                    ),
                )
        except oci.exceptions.ServiceError as exc:
            raise classify_service_error(exc)
        except Exception as exc:
            raise TransientError(f"CreateVcn transport error: {exc}")
        log(f"  created VCN arm-vcn ({vcn.id})")

    try:
        subnets = network.list_subnets(
            compartment_id, vcn_id=vcn.id, display_name="arm-subnet",
            retry_strategy=retry,
        ).data
    except oci.exceptions.ServiceError as exc:
        raise classify_service_error(exc)
    except Exception as exc:
        raise TransientError(f"ListSubnets transport error: {exc}")

    if subnets:
        subnet = subnets[0]
        log(f"  using existing subnet arm-subnet ({subnet.id})")
    else:
        log("  creating subnet arm-subnet (10.0.0.0/24)...")
        try:
            subnet = network.create_subnet(
                oci.core.models.CreateSubnetDetails(
                    compartment_id=compartment_id,
                    vcn_id=vcn.id,
                    display_name="arm-subnet",
                    cidr_block="10.0.0.0/24",
                    prohibit_public_ip_on_vnic=False,
                )
            ).data
        except oci.exceptions.ServiceError as exc:
            raise classify_service_error(exc)
        except Exception as exc:
            raise TransientError(f"CreateSubnet transport error: {exc}")
        log(f"  created subnet arm-subnet ({subnet.id})")
    return subnet.id


def launch_instance(client, compartment_id, ad_name, image_id, subnet_id, ssh_key):
    import oci

    details = oci.core.models.LaunchInstanceDetails(
        compartment_id=compartment_id,
        display_name=INSTANCE_NAME,
        availability_domain=ad_name,
        shape=SHAPE,
        shape_config=oci.core.models.LaunchInstanceShapeConfigDetails(
            ocpus=TARGET_OCPUS,
            memory_in_gbs=TARGET_MEMORY_IN_GBS,
        ),
        source_details=oci.core.models.InstanceSourceViaImageDetails(
            image_id=image_id,
            boot_volume_size_in_gbs=BOOT_VOLUME_SIZE_IN_GBS,
        ),
        create_vnic_details=oci.core.models.CreateVnicDetails(
            subnet_id=subnet_id,
            assign_public_ip=True,
        ),
        metadata={"ssh_authorized_keys": ssh_key},
    )
    try:
        return client.launch_instance(details).data
    except oci.exceptions.ServiceError as exc:
        raise classify_service_error(exc)
    except Exception as exc:
        raise TransientError(f"LaunchInstance transport error: {exc}")


def get_public_ip(client, config, compartment_id, instance_id):
    """Public IP of an instance, or None. Best effort — never fatal."""
    import oci

    try:
        network = oci.core.VirtualNetworkClient(config)
        attachments = client.list_vnic_attachments(
            compartment_id, instance_id=instance_id
        ).data
        if not attachments:
            return None
        vnic = network.get_vnic(attachments[0].vnic_id).data
        return vnic.public_ip
    except Exception:
        return None

# ---------------------------------------------------------------------------
# Discovery — which of the two cases applies?
# ---------------------------------------------------------------------------
def discover_target(client, config):
    """Return the OCID of the instance to upgrade, or None to create one.

    Raises ConfigError (exit 2) when the request is ambiguous, FatalApiError
    on auth/permission errors, TransientError on temporary errors (caller
    retries those).
    """
    compartment_id = config["tenancy"]

    if INSTANCE_ID:
        inst = try_get_instance(client, INSTANCE_ID)
        if inst is not None:
            ocpus, mem = shape_of(inst)
            log(f"Found instance {INSTANCE_ID}: shape {ocpus} OCPU / {mem} GB, "
                f"state {inst.lifecycle_state}")
            return INSTANCE_ID
        log(f"Instance {INSTANCE_ID} not found (404); will create a new "
            f"instance named {INSTANCE_NAME!r} instead")
        return None

    matches = list_instances_by_name(client, compartment_id, INSTANCE_NAME)
    if len(matches) == 1:
        inst = matches[0]
        ocpus, mem = shape_of(inst)
        log(f"Found instance named {INSTANCE_NAME!r} ({inst.id}): shape "
            f"{ocpus} OCPU / {mem} GB, state {inst.lifecycle_state}")
        return inst.id
    if len(matches) > 1:
        raise ConfigError(
            f"Found {len(matches)} instances named {INSTANCE_NAME!r}. Set "
            "OCI_INSTANCE_ID to the OCID of the one to upgrade, e.g.:\n"
            "  export OCI_INSTANCE_ID=ocid1.instance.oc1..xxxx\n"
            "Nothing was sent to OCI beyond the read-only listing."
        )
    log(f"No instance named {INSTANCE_NAME!r} found; will create one")
    return None


# ---------------------------------------------------------------------------
# Upgrade path — the existing loop, unchanged in behaviour
# ---------------------------------------------------------------------------
def upgrade_loop(client):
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


# ---------------------------------------------------------------------------
# Create path — no instance found: LaunchInstance at the target shape
# ---------------------------------------------------------------------------
def create_loop(client, config):
    global INSTANCE_ID

    # SSH key first: nothing is created in OCI without one.
    ssh_key = load_ssh_public_key(config)
    if ssh_key is None:
        log("ERROR: no SSH public key — refusing to create an instance (exit 2)")
        return 2
    log("SSH public key found; preparing to create instance "
        f"{INSTANCE_NAME!r} at {TARGET_OCPUS} OCPU / {TARGET_MEMORY_IN_GBS} GB")

    compartment_id = config["tenancy"]

    # Network / image setup, with a few retries on temporary errors.
    # A fatal error here stops before anything is launched.
    setup_tries = 0
    while True:
        try:
            ad_name = get_availability_domain(config, compartment_id)
            log(f"Availability domain: {ad_name}")
            image_id = get_ubuntu_image(client, compartment_id)
            log(f"Ubuntu {UBUNTU_VERSION} image: {image_id}")
            subnet_id = ensure_network(config, compartment_id)
            break
        except FatalApiError as exc:
            log(f"FATAL during setup: {exc}")
            return 3
        except TransientError as exc:
            setup_tries += 1
            log(f"Transient error during setup ({exc}); attempt {setup_tries}/5")
            if setup_tries >= 5:
                log("FATAL: 5 consecutive transient errors during setup; stopping")
                return 3
            time.sleep(RETRY_INTERVAL)

    attempt = 0
    consecutive_transient = 0
    while True:
        attempt += 1
        log(f"Attempt #{attempt}: creating instance {INSTANCE_NAME!r} at "
            f"{TARGET_OCPUS} OCPU / {TARGET_MEMORY_IN_GBS} GB "
            f"(retry every {RETRY_INTERVAL}s)")
        try:
            new_inst = launch_instance(
                client, compartment_id, ad_name, image_id, subnet_id, ssh_key
            )
        except CapacityError as exc:
            log(f"Attempt #{attempt}: {exc} — will retry in {RETRY_INTERVAL}s")
            time.sleep(RETRY_INTERVAL)
            continue
        except FatalApiError as exc:
            log(f"FATAL on create attempt #{attempt}: {exc}")
            return 3
        except TransientError as exc:
            consecutive_transient += 1
            log(f"Transient error on create attempt #{attempt} ({exc}); "
                f"consecutive={consecutive_transient}")
            if consecutive_transient >= 5:
                log("FATAL: 5 consecutive transient errors; stopping")
                return 3
            time.sleep(RETRY_INTERVAL)
            continue
        consecutive_transient = 0

        # LaunchInstance accepted — the instance now exists. From here on,
        # never launch again: wait for it and verify it instead.
        INSTANCE_ID = new_inst.id
        log(f"Attempt #{attempt}: LaunchInstance ACCEPTED; new instance "
            f"{INSTANCE_ID}, waiting for RUNNING...")
        try:
            if not wait_for_state(client, "RUNNING", CREATE_TIMEOUT,
                                  "starting new instance"):
                log("FATAL: timed out waiting for the new instance to reach "
                    "RUNNING. It exists — re-run the script and discovery by "
                    "name will find it instead of creating a second one.")
                return 3
        except FatalApiError as exc:
            log(f"FATAL: cannot check the new instance: {exc}")
            return 3
        final = get_instance(client)
        f_ocpus, f_mem = shape_of(final)
        public_ip = get_public_ip(client, config, compartment_id, INSTANCE_ID)
        if (f_ocpus, f_mem) == (TARGET_OCPUS, TARGET_MEMORY_IN_GBS) and \
                final.lifecycle_state == "RUNNING":
            log(f"SUCCESS: created instance {INSTANCE_NAME!r} ({INSTANCE_ID}) "
                f"at {TARGET_OCPUS} OCPU / {TARGET_MEMORY_IN_GBS} GB, RUNNING, "
                f"public IP {public_ip or '(check the Console)'} "
                f"after {attempt} attempt(s) — create complete")
            return 0
        log(f"WARNING: new instance is {f_ocpus} OCPU / {f_mem} GB, state "
            f"{final.lifecycle_state}; it exists, so re-running will find it "
            "by name instead of creating another one")
        return 3


# ---------------------------------------------------------------------------
# Main — discover, then dispatch to the upgrade or the create path
# ---------------------------------------------------------------------------
def main() -> int:
    global INSTANCE_ID

    print(f"[{_now()}] Oracle A1 get-or-create retry starting", flush=True)
    print(
        f"[{_now()}] instance name: {INSTANCE_NAME!r}, target: {SHAPE} "
        f"{TARGET_OCPUS} OCPU / {TARGET_MEMORY_IN_GBS} GB, "
        f"retry every {RETRY_INTERVAL}s",
        flush=True,
    )
    loaded = load_client()
    if loaded is None:
        return 2
    client, config = loaded
    log("OCI client ready; region check passed")

    # Graceful shutdown: log it; a restart re-checks state at the top of the loop.
    def _on_signal(signum, _frame):
        log(f"Received signal {signum}; exiting. Next run will re-check instance state.")
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    # --- discovery (read-only), with retries on temporary errors -----------
    consecutive_transient = 0
    target_id = None
    while True:
        try:
            target_id = discover_target(client, config)
            break
        except ConfigError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        except FatalApiError as exc:
            log(f"FATAL during discovery: {exc}")
            return 3
        except TransientError as exc:
            consecutive_transient += 1
            log(f"Transient error during discovery ({exc}); "
                f"consecutive={consecutive_transient}")
            if consecutive_transient >= 5:
                log("FATAL: 5 consecutive transient errors during discovery; stopping")
                return 3
            time.sleep(RETRY_INTERVAL)

    if target_id is not None:
        INSTANCE_ID = target_id
        log(f"Target instance: {INSTANCE_ID} — upgrade path")
        return upgrade_loop(client)

    log("No existing instance to upgrade — create path")
    return create_loop(client, config)


if __name__ == "__main__":
    sys.exit(main())
