# Muse 指令 / Muse Instructions

把下面这段话直接发给你的 Muse，它就会按这个仓库的办法，帮你把甲骨文 A1 实例从 2 核 12G 升到 4 核 24G。

Copy the prompt below and send it to your Muse — it will upgrade your Oracle A1 instance from 2 OCPU / 12 GB to 4 OCPU / 24 GB using this repo.

---

## 中文指令（复制发给 Muse）

```
帮我把甲骨文 Always Free 的 A1 实例从 2 核 12G 升到 4 核 24G，用这个仓库的办法：
https://github.com/2186748980/OCI-A1-upgrade-retry

先读仓库的 README.md，再按下面的步骤做，缺什么就问我要，不要自己编：

1. 先查一下这台实例现在的形状和状态，确认是 VM.Standard.A1.Flex、2 核 12G、在跑着。
   升配要停机，Vaultwarden、节点、订阅会断一会儿，升完再开起来。
2. 教我生成一把甲骨文 API 密钥：控制台右上角头像 → My profile → API Keys →
   Add API key → Generate API key pair，下载 .pem 私钥。
   密钥刚生成要几分钟才生效，写操作一开始可能报 401，不要反复试，等几分钟再试。
3. 拿到我的 .pem 和 config 之后，放到 ~/.oci/（chmod 600），再把实例 OCID
   填进 OCI_INSTANCE_ID，启动仓库里的重试循环（systemd 服务 + 20 分钟看门狗，
   每 120 秒试一次）。
4. 每次尝试：先停机 → 调 UpdateInstance 改 4 核 24G → 报 Out of host capacity
   就立刻把机子开回来再等 120 秒；401/403/429 这类错立刻停，不要硬重试，防锁号。
5. 升成功之后：核对实例是 4 核 24G 且 RUNNING、IP 没变，再用 Usage API 拉每天的
   费用，确认 Compute、Block Storage、网络全是 $0.0000 才算免费。
   核完告诉我去控制台把这把 API 密钥删掉，再把重试服务停掉。

注意：2026-06-15 之后甲骨文把免费 A1 额度降到了 2 核 12G，升到 4 核 24G
不一定免费，没核到 $0 之前别跟我说“免费”。
```

## English prompt (copy and send to Muse)

```
Upgrade my Oracle Cloud Always Free A1 instance from 2 OCPU / 12 GB to
4 OCPU / 24 GB, using this repo:
https://github.com/2186748980/OCI-A1-upgrade-retry

Read the repo's README.md first, then follow these steps. Ask me for
anything that's missing — never invent credentials or IDs:

1. Check the instance's current shape and state first. Confirm it is
   VM.Standard.A1.Flex, 2 OCPU / 12 GB, RUNNING. Resizing needs a stop,
   so Vaultwarden, my proxy nodes and the subscription page will go down
   briefly, then come back up.
2. Walk me through creating an OCI API key: Console top-right avatar →
   My profile → API Keys → Add API key → Generate API key pair, download
   the .pem private key. A newly created key takes a few minutes before
   write calls work — a 401 at first does not mean the key is wrong;
   wait a few minutes and retry once, don't hammer it.
3. Once I give you the .pem and the config snippet, put them under
   ~/.oci/ (chmod 600), set OCI_INSTANCE_ID to the instance OCID, and
   start the retry loop from the repo (systemd service + 20-minute
   watchdog, one attempt every 120 seconds).
4. Each attempt: stop the instance → call UpdateInstance to 4 OCPU /
   24 GB → on "Out of host capacity", start the instance back up
   immediately and wait 120 s. On 401 / 403 / 429 or any other non-capacity
   error, stop at once — never blindly retry auth or rate-limit errors.
5. After success: verify the instance is 4 OCPU / 24 GB and RUNNING with
   the same public IP, then pull daily costs from the Usage API and
   confirm Compute, Block Storage and networking are all $0.0000 before
   calling it free. Then tell me to delete the API key in the Console
   and stop the retry service.

Note: since 2026-06-15 Oracle lowered the Always Free A1 allowance to
2 OCPU / 12 GB, so 4 OCPU / 24 GB is not necessarily free — don't tell
me it's free until the $0 billing is verified.
```

## 仓库一句话说明 / Repo description

- 中文：循环调用甲骨文官方 API，把已有的免费 A1 实例从 2 核 12G 升到 4 核 24G，直到机房有容量为止。
- English: Loop the official OCI API until an existing Always Free A1 instance upgrades from 2 OCPU / 12 GB to 4 OCPU / 24 GB.
