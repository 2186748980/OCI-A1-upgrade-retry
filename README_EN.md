<div align="center">

# OCI A1 Upgrade Retry

### Oracle Always Free A1: create a new 4 OCPU / 24 GB instance if you have none, or upgrade your 2 OCPU / 12 GB one to 4 OCPU / 24 GB

**Loop the official OCI API until the host has capacity.**

[![中文](https://img.shields.io/badge/中文-中文版-4c9aff)](./README.md)
[![Oracle](https://img.shields.io/badge/Oracle-A1%20Free-C74634)](https://www.oracle.com/cloud/free/)
[![Python](https://img.shields.io/badge/Python-3.12%2B-3776ab)](https://www.python.org/)
[![Retry](https://img.shields.io/badge/Retry-every%20120s-2ea44f)](./upgrade_retry.py)
[![License](https://img.shields.io/github/license/2186748980/OCI-A1-upgrade-retry)](./LICENSE)

<br>

**First time here?** → [Quick start](#quick-start)  
**Want Muse to do it for you?** → [Muse instructions](./MUSE_INSTRUCTIONS.md)  
**How are the two cases decided?** → [Two cases](#two-cases)

</div>

---

## ⚡ Quick start

```bash
git clone https://github.com/2186748980/OCI-A1-upgrade-retry.git
cd OCI-A1-upgrade-retry
python3 -m venv venv
./venv/bin/pip install oci
```

Two more things, then you can run it:

1. **API key**: Console top-right avatar → **My profile** → **API Keys** → **Add API key** → **Generate API key pair**. Download the `.pem` private key into `~/.oci/` (`chmod 600`) and paste the config snippet the Console shows into `~/.oci/config`.
2. **Tell the script which instance to aim at** (either one is enough — if you give neither, it looks for one named `arm-server`, and creates one if there is none):

```bash
export OCI_INSTANCE_ID=ocid1.instance.oc1..xxxx   # upgrade this one
# or
export OCI_INSTANCE_NAME=arm-server               # find by name / name the new one
```

Creating an instance also needs an SSH public key (without it the script refuses to create anything):

```bash
ssh-keygen -t ed25519 -f ~/.oci/ssh-key   # if you have no key pair yet
export OCI_SSH_PUBLIC_KEY_FILE=~/.oci/ssh-key.pub
```

Then:

```bash
./venv/bin/python upgrade_retry.py   # foreground, logs to stdout and upgrade_retry.log
# or run it in the background without systemd:
./run.sh
```

> A newly created API key takes a few minutes before write calls work — if the first attempt fails with 401 `NotAuthenticated`, wait a few minutes and try again. Don't hammer it.

---

## 🌟 What is this?

Getting 4 OCPU / 24 GB on an Oracle Always Free A1 instance (`VM.Standard.A1.Flex`) isn't hard to operate — the hard part is **host capacity**. The Console just says `Out of host capacity`, and all you can do is wait. This script does the waiting for you.

**OCI A1 Upgrade Retry is not an instance-grabbing tool, and it is not an official Oracle project.**

It is a retry loop: every 120 seconds it calls the official API. When capacity appears, it upgrades. When it doesn't, it puts the instance back the way it was and waits for the next round.

```text
        Have a 2 OCPU / 12 GB instance ──┐
                                         │
        Have no instance ────────────────┼──→ Check if an instance exists
                                         │         │
                                         │         ▼
                                         │    Found → upgrade
                                         │    Not found → create a new 4 OCPU / 24 GB one
                                         │         │
                                         │         ▼
                                         │    Capacity? ── No → restore, wait 120 s, retry
                                         │         │
                                         │         ▼
                                         │    Yes → 4 OCPU / 24 GB, RUNNING
```

> **One goal above all: a failed attempt never leaves your instance stopped.**

---

## 📦 Two cases

| Case | What the script does | Result |
| --- | --- | --- |
| No instance | `LaunchInstance` creates a new 4 OCPU / 24 GB instance | New instance, RUNNING, new OCID and public IP in the log |
| Have a 2 OCPU / 12 GB instance | `UpdateInstance` upgrades it to 4 OCPU / 24 GB | Same instance, same IP and boot volume |
| Already 4 OCPU / 24 GB and RUNNING | Nothing | Reports success and exits |

Discovery first, then decide:

```text
Is OCI_INSTANCE_ID set?
      │
      ├─ Yes → GetInstance on that OCID
      │         ├─ Found → upgrade
      │         ├─ 404 → create
      │         └─ Already 4 OCPU / 24 GB and RUNNING → success
      │
      └─ No → look for an instance named OCI_INSTANCE_NAME (default arm-server)
                ├─ One match → upgrade
                ├─ No match → create
                └─ Several matches → stop, ask you to set OCI_INSTANCE_ID
```

---

## 🧠 How it works

### Upgrade

1. `GetInstance` — already at the target shape and RUNNING → success, exit 0.
2. Instance RUNNING → stop it (changing a Flex shape requires the instance to be stopped, same as the Console flow) and wait for STOPPED.
3. `UpdateInstance` to the target `shape_config` (default 4 OCPU / 24 GB).
4. Success → start the instance, wait for RUNNING, verify the shape.
5. `Out of host capacity` → **start the instance back up first**, wait for RUNNING, sleep 120 s, retry. Your services are down for roughly a minute per attempt.
6. Any other API error (401 / 403 / 404 / 429, permission, parameter) → **stop immediately, exit 3**. Blindly retrying auth or rate-limit errors risks locking the account — deliberately different from `oci_retry.py`, which retries every `ServiceError`.

### Create

1. **Check the SSH public key first** — missing → exit 2, nothing is created. The script never creates an instance without an SSH key and never generates a key silently.
2. Reuse the VCN `arm-vcn` / subnet `arm-subnet` if they exist, else create them (internet gateway, `0.0.0.0/0` route, ingress 22/80/443). Pick the first availability domain and the newest Canonical Ubuntu image.
3. `LaunchInstance` at the target shape (default 4 OCPU / 24 GB, boot volume 100 GB). On `Out of host capacity`, sleep 120 s and retry. Any other API error → **stop immediately, exit 3**, same fatal rule as the upgrade path.
4. Once accepted → wait for RUNNING, verify the shape, log SUCCESS with the new instance OCID and public IP. **The create path never deletes or modifies any existing instance.** If the script is killed after a create was accepted, re-running it finds the new instance by name and finishes from there instead of creating a second one.

---

## 🔧 Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `OCI_INSTANCE_ID` | — (optional) | OCID of the instance to upgrade. If unset, discovery by name runs instead |
| `OCI_INSTANCE_NAME` | `arm-server` | Display name to look for / to give a new instance |
| `OCI_REGION` | region in `~/.oci/config` | Region identifier, e.g. `ap-singapore-1` |
| `OCI_TARGET_OCPUS` | `4` | Target OCPU count |
| `OCI_TARGET_MEMORY_GBS` | `24` | Target memory in GB |
| `OCI_RETRY_INTERVAL` | `120` | Seconds between attempts |
| `OCI_CONFIG_FILE` | `~/.oci/config` | Path to the OCI config file |
| `OCI_BOOT_VOLUME_SIZE_IN_GBS` | `100` | Boot volume size for a *new* instance (Always Free total: 200 GB) |
| `OCI_UBUNTU_VERSION` | `24.04` | Ubuntu version for a *new* instance |
| `OCI_SSH_PUBLIC_KEY_FILE` | `~/.oci/ssh-key.pub` | SSH public key file for a *new* instance |
| `OCI_SSH_PUBLIC_KEY` | — | Raw SSH public key text (overrides the file) |

`~/.oci/config` example:

```ini
[DEFAULT]
user=ocid1.user.oc1..xxxx
fingerprint=xx:xx:xx:xx:xx:xx:xx:xx:xx:xx:xx:xx:xx:xx:xx:xx
tenancy=ocid1.tenancy.oc1..xxxx
region=ap-singapore-1
key_file=~/.oci/oci_api_key.pem
```

---

## 🔄 Running it long-term

Nobody knows how long the upgrade takes — the original author needed **1448 attempts over about 3 days**. systemd + watchdog is the low-effort way:

```bash
# 1. Edit the placeholder paths in oci-upgrade-retry.service
#    (/home/YOUR_USER/...) and copy the units in:
sudo cp oci-upgrade-retry.service oci-upgrade-retry-watchdog.service \
        oci-upgrade-retry-watchdog.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable oci-upgrade-retry.service oci-upgrade-retry-watchdog.timer

# 2. Start
sudo systemctl start oci-upgrade-retry.service
sudo systemctl start oci-upgrade-retry-watchdog.timer

# 3. Watch
sudo systemctl status oci-upgrade-retry.service
tail -f upgrade_retry.log
```

The watchdog checks every 20 minutes and restarts the service if it died.

> `RestartPreventExitStatus=2 3`: a missing config (exit 2) or a fatal API error (exit 3) is *not* restarted — only crashes are. The watchdog also refuses to restart after a `FATAL` line in the log, so a bad API key can't hammer OCI or lock the account.
>
> Stopping the service mid-cycle can leave the instance STOPPED; the watchdog (or the next run) re-checks the state first and starts it back up. Check the log before stopping.

`usage_check.py` is a small read-only helper: it lists your instances' shapes and pulls daily Usage API costs (grouped by service) so you can confirm the upgrade really billed $0. Edit the date range at the top before running it.

---

## 📁 Project structure

```text
OCI-A1-upgrade-retry/
│
├── upgrade_retry.py               # ⭐ Main loop: check for an instance, then upgrade or create
├── README.md                      # Project home (Chinese)
├── README_EN.md                   # Project home (English)
├── MUSE_INSTRUCTIONS.md           # Copy-paste prompt for Muse (Chinese + English)
├── usage_check.py                 # Read-only helper: instance shapes + daily costs
├── oci-upgrade-retry.service      # systemd service
├── oci-upgrade-retry-watchdog.service
├── oci-upgrade-retry-watchdog.timer  # Watchdog, every 20 minutes
├── watchdog.sh                    # Watchdog logic
├── run.sh                         # Manual background start (no systemd)
└── LICENSE                        # MIT
```

---

## ❓ FAQ

### The key was just created and I get 401 — is the key wrong?

Not necessarily. Write calls (STOP / START / UpdateInstance / LaunchInstance) take a few minutes to work on a new key, while reads work right away. Wait a few minutes and restart once; don't hammer it.

### Is 4 OCPU / 24 GB definitely free?

**Not necessarily.** Since 2026-06-15 Oracle lowered the Always Free A1 allowance from 4 OCPU + 24 GB to **2 OCPU + 12 GB** (per the README of WendyChen330/oci-arm-retry). Whether a PAYG tenancy still gets 4/24 free depends on your account — pull the daily costs with `usage_check.py` and confirm Compute, Block Storage and networking are all $0.0000 before calling it free.

### I stopped the service mid-upgrade — will the instance stay stopped?

It can be left STOPPED. The watchdog (or the next run) re-checks the state first and starts it back up. Check the log before stopping.

### The script was killed while creating — will it create a second instance?

No. Re-running finds the new instance by name and finishes from there.

### Is this an official Oracle project?

**No.** A personal project that only calls the official `oci` SDK.

---

## 🔗 Sources

- [linux.do post 3236909](https://linux.do/t/topic/3236909): "Let Muse grab Oracle Osaka: from 0 to 2C12G, then upgrade to 4C24G" — where this method comes from
- [WendyChen330/oci-arm-retry](https://github.com/WendyChen330/oci-arm-retry): the original author's instance-claiming scripts (`LaunchInstance` only, no upgrade script)

---

## ⚠️ After success

1. Confirm the instance is at the target shape and RUNNING. Upgrade case: same public IP and boot volume as before. Create case: note the new public IP from the log — that is the address you SSH to.
2. **Revoke the API key in the Console** (My profile → API Keys → delete it). It was only needed for the retry loop.
3. **Verify the bill is $0** (see the FAQ above). Don't treat it as free until the $0 is verified.
4. Stop and disable the service and timer: `sudo systemctl stop/disable oci-upgrade-retry oci-upgrade-retry-watchdog.timer`.

Also:

- No credentials are hardcoded or logged anywhere in this repo. The script only reads `~/.oci/config` and its `.pem` key file.
- Never commit `.pem` / `.key` files, `~/.oci/config`, `proxy.env`, or `*.log` — see `.gitignore`.
- Every upgrade attempt briefly stops the instance (~1 minute of downtime per cycle). Don't run this against an instance carrying anything that can't tolerate that.

---

## ❤️ Thanks

Thanks to:

- [WendyChen330](https://github.com/WendyChen330) and the `oci-arm-retry` project
- The author of [linux.do post 3236909](https://linux.do/t/topic/3236909)
- Everyone who asked questions, reported issues, and helped test

Without the original post's method, this script wouldn't exist.

---

<div align="center">

### If this project helped you, give the repo a ⭐ Star

**Capacity is the whole game — this script does the waiting for you.**

</div>
