# OCI A1 Get-or-Create Retry

Two cases, one script:

- **No instance yet** → create a new Always Free `VM.Standard.A1.Flex`
  instance directly at 4 OCPU / 24 GB (`LaunchInstance`), retrying on
  "Out of host capacity" until the host accepts it.
- **An instance already exists** (typically 2 OCPU / 12 GB) → upgrade it
  to 4 OCPU / 24 GB (`UpdateInstance`). Each attempt stops the instance,
  tries the resize, and starts the instance back up, so a failed attempt
  never leaves your instance stopped.

没有机子就直接建一台 4 核 24G，有 2 核 12G 的机子就把它升到 4 核 24G。
建机子用 `LaunchInstance`，升配用 `UpdateInstance`，都是循环调甲骨文
官方 API 直到机房有容量为止；每次升配尝试都会先停机、再改配置，失败
就立刻把机子开回来，不会把实例晾在停机状态。

Which case applies is decided by discovery, in order:

1. `OCI_INSTANCE_ID` is set → `GetInstance` on that OCID. Found → upgrade.
   404 NotFound → create. Already 4/24 and RUNNING → success.
2. `OCI_INSTANCE_ID` is not set → list instances and look for one named
   `OCI_INSTANCE_NAME` (default `"arm-server"`). One match → upgrade.
   No match → create. More than one match → the script stops and asks
   you to set `OCI_INSTANCE_ID`.

先按 `OCI_INSTANCE_ID` 查，查不到就按名字 `OCI_INSTANCE_NAME`（默认
`arm-server`）找，找到就升配，找不到就新建；同名有多个就停下来让
你指定 OCID。

## Background / 来源

Method follows the second stage of the
[linux.do post 3236909](https://linux.do/t/topic/3236909) ("Let Muse grab
Oracle Osaka: from 0 to 2C12G, then upgrade to 4C24G"). That post's repo,
[WendyChen330/oci-arm-retry](https://github.com/WendyChen330/oci-arm-retry),
contains `LaunchInstance` scripts for claiming a *new* instance — the
create path here follows the same approach (auto-create a VCN/subnet/
internet gateway if missing, newest Ubuntu image, SSH public key) — and
describes a second stage that loops `UpdateInstance` to resize an
*existing* instance (the upgrade path here).

The original author needed **1448 attempts over about 3 days** at a
120-second interval before the resize was accepted. Patience is the whole
game — the script does the waiting for you.

原帖作者升配阶段试了 **1448 次、约 3 天**（120 秒一次）才成功。等的就是
容量，这脚本替你等。

## How it works / 工作流程

Discovery first（先查有没有机子）:

0. `OCI_INSTANCE_ID` set → `GetInstance`. `OCI_INSTANCE_ID` unset →
   list instances named `OCI_INSTANCE_NAME`. Found → upgrade path
   below. Not found (404 / no match) → create path below. Several
   matches → exit 2, set `OCI_INSTANCE_ID`.

Upgrade path（升配）:

1. `GetInstance` — already at the target shape and RUNNING → success, exit 0.
2. Instance RUNNING → stop it (changing a Flex shape requires the
   instance to be stopped, same as the Console flow) and wait for STOPPED.
3. `UpdateInstance` to the target `shape_config` (default 4 OCPU / 24 GB).
4. Success → start the instance, wait for RUNNING, verify the shape.
5. `Out of host capacity` → **start the instance back up first**, wait
   for RUNNING, sleep 120 s, retry. Your services are down for roughly
   a minute per attempt.
6. Any other API error (401 / 403 / 404 / 429, permission, parameter) →
   **stop immediately, exit 3**. Blindly retrying auth or rate-limit
   errors risks locking the account — deliberately different from
   `oci_retry.py`, which retries every `ServiceError`.

Create path（新建）:

1. Check the SSH public key first — missing → exit 2, nothing is
   created. The script never creates an instance without an SSH key
   and never generates a key silently.
2. Reuse the VCN `arm-vcn` / subnet `arm-subnet` if they exist, else
   create them (internet gateway, `0.0.0.0/0` route, ingress 22/80/443).
   Pick the first availability domain and the newest Canonical Ubuntu
   image for the target shape.
3. `LaunchInstance` at the target shape (default 4 OCPU / 24 GB, boot
   volume 100 GB). On `Out of host capacity`, sleep 120 s and retry.
   Any other API error → **stop immediately, exit 3**, same fatal rule
   as the upgrade path.
4. Once accepted → wait for RUNNING, verify the shape, log SUCCESS with
   the new instance OCID and public IP. The create path never deletes
   or modifies any existing instance. If the script is killed after a
   create was accepted, re-running it finds the new instance by name
   and finishes from there instead of creating a second one.

## Requirements / 准备

- Python 3.12+
- An OCI API key (generate it yourself in the Console — see below)
- The instance must already exist in your tenancy's home region, **or**
  nothing at all — the script creates one if there is none
- For the create path: an SSH key pair. The public key goes on the new
  instance; without it the script refuses to create anything

```bash
python3 -m venv venv
./venv/bin/pip install oci
```

## Setup / 配置

1. In the Oracle Console: top-right avatar → **My profile** → **API Keys**
   → **Add API key** → **Generate API key pair** → download the `.pem`
   private key. (The private key is only offered for download once.)
2. Save it and lock it down:

   ```bash
   mkdir -p ~/.oci
   mv ~/Downloads/oci_api_key.pem ~/.oci/oci_api_key.pem
   chmod 600 ~/.oci/oci_api_key.pem
   ```

3. Paste the configuration snippet the Console shows into `~/.oci/config`
   (`chmod 600 ~/.oci/config` too):

   ```ini
   [DEFAULT]
   user=ocid1.user.oc1..xxxx
   fingerprint=xx:xx:xx:xx:xx:xx:xx:xx:xx:xx:xx:xx:xx:xx:xx:xx
   tenancy=ocid1.tenancy.oc1..xxxx
   region=ap-singapore-1
   key_file=~/.oci/oci_api_key.pem
   ```

4. Tell the script what to aim at. Either is enough — if you give
   neither, it looks for an instance named `arm-server`, and creates
   one if there is none:

   ```bash
   export OCI_INSTANCE_ID=ocid1.instance.oc1..xxxx   # upgrade this one
   # or
   export OCI_INSTANCE_NAME=arm-server               # find by name / name the new one
   ```

   Find an existing instance's OCID in the Console: Compute → Instances
   → your instance → Instance information → OCID.

5. For the create path only, provide an SSH public key (one of these,
   in priority order — the script checks them before creating anything):

   ```bash
   ssh-keygen -t ed25519 -f ~/.oci/ssh-key  # if you have no key pair yet
   export OCI_SSH_PUBLIC_KEY_FILE=~/.oci/ssh-key.pub
   # or paste the .pub contents:
   export OCI_SSH_PUBLIC_KEY="ssh-ed25519 AAAA..."
   # or add ssh_public_key_file=<path to your .pub> to ~/.oci/config
   ```

### Environment variables / 环境变量

| Variable | Default | Meaning |
|---|---|---|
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

## Run / 运行

```bash
# Foreground (logs to stdout and upgrade_retry.log)
./venv/bin/python upgrade_retry.py

# Or in the background without systemd:
./run.sh
```

### systemd + watchdog (recommended for long runs / 推荐长期挂)

The service keeps the loop alive across reboots; the watchdog checks
every 20 minutes and restarts it if it died (mirroring the original
author's setup, whose cloud machine would occasionally kill the service).

```bash
# 1. Edit the placeholder paths in oci-upgrade-retry.service
#    (/home/YOUR_USER/..., OCI_INSTANCE_ID) and copy the units in:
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

Notes:

- The service runs as `root` in the unit file because `systemctl --user`
  has no session bus on some headless machines. Adjust `User=` and the
  `HOME` / `OCI_CONFIG_FILE` paths to your setup.
- `RestartPreventExitStatus=2 3`: a missing config (exit 2) or a fatal API
  error (exit 3) is *not* restarted — only crashes are. The watchdog
  also refuses to restart after a `FATAL` line in the log, so a bad API
  key can't hammer OCI or lock the account.
- Stopping the service mid-cycle can leave the instance STOPPED; the
  watchdog (or the next run) re-checks the state first and starts it
  back up. Check the log before stopping.

`usage_check.py` is a small read-only helper: it lists your instances'
shapes and pulls daily Usage API costs (grouped by service) so you can
confirm the upgrade really billed $0. Edit the date range at the top
before running it.

## After success / 成功之后必须做的事

1. Confirm the instance is at the target shape and RUNNING. Upgrade
   case: same public IP and boot volume as before. Create case: note
   the new public IP from the log — that is the address you SSH to.
2. **Revoke the API key in the Console** (My profile → API Keys →
   delete it). It was only needed for the retry loop.
3. **Verify the bill is $0.** Set a $1 budget alert and pull the daily
   Usage API costs (see `usage_check.py`): Compute, Block Storage and
   network should all be $0.0000. ⚠️ **Do not assume 4 OCPU / 24 GB is
   free:** Oracle's Always Free page lowered the Ampere A1 allowance
   from 4 OCPU + 24 GB to **2 OCPU + 12 GB per tenancy on 2026-06-15**
   (per the README of WendyChen330/oci-arm-retry). Whether a PAYG
   tenancy still gets 4/24 free depends on your account — check the
   actual charges before treating the upgrade as free.
4. Stop and disable the service and timer:
   `sudo systemctl stop/disable oci-upgrade-retry oci-upgrade-retry-watchdog.timer`.

## Safety notes / 安全说明

- No credentials are hardcoded or logged anywhere in this repo. The
  script only reads `~/.oci/config` and its `.pem` key file.
- Never commit `.pem` / `.key` files, `~/.oci/config`, `proxy.env`, or
  `*.log` — see `.gitignore`.
- A newly created API key can take a few minutes before write calls
  (STOP / START / UpdateInstance / LaunchInstance) are accepted, while
  reads already work — if the first attempt fails with 401
  `NotAuthenticated`, wait a few minutes and restart; do not hammer it.
- Every upgrade attempt briefly stops the instance (~1 minute of
  downtime per cycle). Don't run this against an instance carrying
  anything that can't tolerate that.
- The create path never deletes or modifies any existing instance, and
  never creates an instance without an SSH public key. If it is killed
  after a create was accepted, re-running it finds the new instance by
  name instead of creating a second one.

## Files / 文件

| File | Purpose |
|---|---|
| `upgrade_retry.py` | Main get-or-create retry loop (official `oci` SDK only) |
| `MUSE_INSTRUCTIONS.md` | Copy-paste prompt for Muse (Chinese + English) |
| `usage_check.py` | Read-only helper: instance shapes + daily usage costs |
| `oci-upgrade-retry.service` | systemd service |
| `oci-upgrade-retry-watchdog.service` / `.timer` | Watchdog, every 20 minutes |
| `watchdog.sh` | Watchdog logic |
| `run.sh` | Manual background start (no systemd) |

## License

MIT — see [LICENSE](LICENSE).
