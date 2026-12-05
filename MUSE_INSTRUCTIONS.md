# Muse 指令 / Muse Instructions

把下面这段话直接发给你的 Muse，它就会按这个仓库的办法，帮你弄到一台
4 核 24G 的甲骨文 A1 实例：没有就直接建一台 4 核 24G，有 2 核 12G
的就升到 4 核 24G。

Copy the prompt below and send it to your Muse — it will get you an
Oracle A1 instance at 4 OCPU / 24 GB using this repo: creating one
directly at 4/24 if there is none, upgrading a 2/12 one if there is.

---

## 中文指令（复制发给 Muse）

```
帮我把甲骨文 Always Free 的 A1 实例弄到 4 核 24G，用这个仓库的办法：
https://github.com/2186748980/OCI-A1-upgrade-retry

先读仓库的 README.md，再按下面的步骤做，缺什么就问我要，不要自己编：

1. 先查一下有没有机子：按 OCI_INSTANCE_ID 查，没有就按名字（默认 arm-server）
   找。找到一台 2 核 12G 的就升到 4 核 24G；一台都没有就直接新建一台
   4 核 24G；已经是 4 核 24G 在跑着就直接告诉我不用动。
   升配要停机，Vaultwarden、节点、订阅会断一会儿，升完再开起来。
2. 教我生成一把甲骨文 API 密钥：控制台右上角头像 → My profile → API Keys →
   Add API key → Generate API key pair，下载 .pem 私钥。
   密钥刚生成要几分钟才生效，写操作一开始可能报 401，不要反复试，等几分钟再试。
3. 新建机子要一把 SSH 公钥：没有就帮我生成一对（ssh-keygen -t ed25519），
   公钥交给脚本（OCI_SSH_PUBLIC_KEY_FILE 或 OCI_SSH_PUBLIC_KEY），没有公钥
   绝不建机子，也别偷偷替我生成了不告诉我。
4. 拿到我的 .pem 和 config 之后，放到 ~/.oci/（chmod 600），再把实例 OCID
   或名字告诉脚本，启动仓库里的重试循环（systemd 服务 + 20 分钟看门狗，
   每 120 秒试一次）。
5. 每次尝试：升配是先停机 → 调 UpdateInstance 改 4 核 24G；新建是调
   LaunchInstance 直接建 4 核 24G。报 Out of host capacity 就等 120 秒再试，
   升配失败要立刻把机子开回来；401/403/429 这类错立刻停，不要硬重试，防锁号。
6. 成功之后：核对实例是 4 核 24G 且 RUNNING，升配的 IP 没变，新建的把新
   公网 IP 告诉我；再用 Usage API 拉每天的费用，确认 Compute、Block Storage、
   网络全是 $0.0000 才算免费。
   核完告诉我去控制台把这把 API 密钥删掉，再把重试服务停掉。

注意：2026-06-15 之后甲骨文把免费 A1 额度降到了 2 核 12G，升到 4 核 24G
不一定免费，没核到 $0 之前别跟我说“免费”。
```

## English prompt (copy and send to Muse)

```
Get me an Oracle Cloud Always Free A1 instance at 4 OCPU / 24 GB, using
this repo:
https://github.com/2186748980/OCI-A1-upgrade-retry

Read the repo's README.md first, then follow these steps. Ask me for
anything that's missing — never invent credentials or IDs:

1. Check whether an instance already exists: by OCI_INSTANCE_ID first,
   then by display name (default "arm-server"). If a 2 OCPU / 12 GB
   instance exists, upgrade it to 4 OCPU / 24 GB. If there is none at
   all, create a new one directly at 4 OCPU / 24 GB. If one is already
   4 OCPU / 24 GB and RUNNING, just tell me — nothing to do. Resizing
   needs a stop, so Vaultwarden, my proxy nodes and the subscription
   page will go down briefly, then come back up.
2. Walk me through creating an OCI API key: Console top-right avatar →
   My profile → API Keys → Add API key → Generate API key pair, download
   the .pem private key. A newly created key takes a few minutes before
   write calls work — a 401 at first does not mean the key is wrong;
   wait a few minutes and retry once, don't hammer it.
3. Creating a new instance needs an SSH public key. If I don't have one,
   generate a key pair (ssh-keygen -t ed25519) and give the public key
   to the script (OCI_SSH_PUBLIC_KEY_FILE or OCI_SSH_PUBLIC_KEY).
   Never create an instance without an SSH key, and never generate one
   silently without telling me.
4. Once I give you the .pem and the config snippet, put them under
   ~/.oci/ (chmod 600), point the script at the instance (OCID or
   name), and start the retry loop from the repo (systemd service +
   20-minute watchdog, one attempt every 120 seconds).
5. Each attempt: upgrade = stop the instance → call UpdateInstance to
   4 OCPU / 24 GB; create = call LaunchInstance directly at 4 OCPU /
   24 GB. On "Out of host capacity", wait 120 s and retry; a failed
   upgrade must start the instance back up immediately. On 401 / 403 /
   429 or any other non-capacity error, stop at once — never blindly
   retry auth or rate-limit errors.
6. After success: verify the instance is 4 OCPU / 24 GB and RUNNING —
   an upgraded instance keeps its public IP, a new one gets a new
   public IP, tell me which it is — then pull daily costs from the
   Usage API and confirm Compute, Block Storage and networking are all
   $0.0000 before calling it free. Then tell me to delete the API key
   in the Console and stop the retry service.

Note: since 2026-06-15 Oracle lowered the Always Free A1 allowance to
2 OCPU / 12 GB, so 4 OCPU / 24 GB is not necessarily free — don't tell
me it's free until the $0 billing is verified.
```

## 仓库一句话说明 / Repo description

- 中文：没有机子就直接建一台 4 核 24G，有 2 核 12G 的机子就升到 4 核 24G，循环调甲骨文官方 API 直到机房有容量为止。
- English: Create an Always Free A1 instance directly at 4 OCPU / 24 GB if there is none, or upgrade a 2/12 one to 4/24 — looping the official OCI API until the host has capacity.
