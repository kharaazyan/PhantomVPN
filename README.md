<div align="center">

# Phantom VPN

### Self-Hosted Multi-Region VPN Platform with Telegram Bot Management

[![Terraform](https://img.shields.io/badge/Terraform-%3E%3D1.5-7B42BC?logo=terraform&logoColor=white)](https://www.terraform.io/)
[![Python](https://img.shields.io/badge/Python-3.10+-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Xray](https://img.shields.io/badge/Xray-VLESS-00C7B7?logo=v2ray&logoColor=white)](https://github.com/XTLS/Xray-core)
[![GCP](https://img.shields.io/badge/Google%20Cloud-Compute-4285F4?logo=googlecloud&logoColor=white)](https://cloud.google.com/)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-15+-336791?logo=postgresql&logoColor=white)](https://www.postgresql.org/)
[![License](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

**Deploy a production-grade VPN infrastructure across multiple regions with a single `terraform apply`.**<br/>
**Manage users, subscriptions, and keys entirely through a Telegram bot.**

<br/>

```
 ██████╗ ██╗  ██╗ █████╗ ███╗   ██╗████████╗ ██████╗ ███╗   ███╗
 ██╔══██╗██║  ██║██╔══██╗████╗  ██║╚══██╔══╝██╔═══██╗████╗ ████║
 ██████╔╝███████║███████║██╔██╗ ██║   ██║   ██║   ██║██╔████╔██║
 ██╔═══╝ ██╔══██║██╔══██║██║╚██╗██║   ██║   ██║   ██║██║╚██╔╝██║
 ██║     ██║  ██║██║  ██║██║ ╚████║   ██║   ╚██████╔╝██║ ╚═╝ ██║
 ╚═╝     ╚═╝  ╚═╝╚═╝  ╚═╝╚═╝  ╚═══╝   ╚═╝    ╚═════╝ ╚═╝     ╚═╝
                          V P N
```

</div>

---

## Table of Contents

- [Overview](#overview)
- [Architecture](#architecture)
- [Quick Start](#quick-start)
- [Configuration Reference](#configuration-reference)
- [Bot Capabilities](#bot-capabilities)
- [Repository Structure](#repository-structure)
- [What Runs Where](#what-runs-where)
- [Operations](#operations)
- [Security](#security)
- [Data Model](#data-model)
- [Client API Reference](#client-api-reference)
- [Environment Variables](#environment-variables)
- [Troubleshooting](#troubleshooting)
- [Limitations](#limitations)
- [Tech Stack](#tech-stack)

---

## Overview

Phantom VPN is a complete infrastructure-as-code platform for deploying and managing a private VPN service. It combines **Terraform** for multi-cloud provisioning, **Xray** for high-performance encrypted tunneling, and a **Telegram bot** for user-friendly management — all backed by **PostgreSQL** for persistent state.

The system supports multi-region deployments across Google Cloud Platform, with an optional **VLESS+Reality relay** on Yandex Cloud that disguises VPN traffic as regular HTTPS — making it resistant to deep packet inspection and network-level blocking.

### Key Features

| Feature | Description |
|---------|-------------|
| **Multi-Region VPN** | Deploy VPN nodes across any number of GCP regions with a single config |
| **Telegram Bot UI** | Full user and admin experience through Telegram — no web panel needed |
| **Role-Based Access** | Three-tier access control: `user`, `mod`, `admin` |
| **Subscription Engine** | Automatic expiration tracking, renewal warnings, and key lifecycle |
| **Reality Relay** | Optional anti-censorship relay on port 443 with VLESS+Reality protocol |
| **Infrastructure as Code** | Full Terraform automation — reproducible, version-controlled deployments |
| **Health Monitoring** | Automated server health checks with owner alerts on outages |
| **Database Backups** | Scheduled PostgreSQL backups with retention policy and in-bot restore |
| **Security Hardening** | UFW, fail2ban, unattended-upgrades, ED25519 SSH keys out of the box |

---

## Architecture

### High-Level System Design

```mermaid
flowchart TB
    subgraph Users["👥 End Users"]
        U1["📱 Telegram Client"]
        U2["💻 VPN Client (Hiddify)"]
    end

    subgraph Control["🎛️ Control Plane"]
        TG["Telegram API"]
        BOT["Bot Server<br/><i>Python + PostgreSQL</i><br/><code>e2-small</code>"]
    end

    subgraph Data["🌐 Data Plane — GCP"]
        direction LR
        VPN1["VPN Node<br/>Stockholm 🇸🇪"]
        VPN2["VPN Node<br/>Los Angeles 🇺🇸"]
        VPN3["VPN Node<br/>Helsinki 🇫🇮"]
        VPNN["VPN Node<br/>... more regions"]
    end

    subgraph Relay["🛡️ Anti-Censorship Layer (Optional)"]
        RLY["Reality Relay<br/><i>Yandex Cloud</i><br/>Port 443 · VLESS+Reality"]
    end

    U1 <-->|"Commands & Keys"| TG
    TG <-->|"Webhook / Polling"| BOT
    BOT -->|"SSH"| VPN1
    BOT -->|"SSH"| VPN2
    BOT -->|"SSH"| VPN3
    BOT -->|"SSH"| VPNN
    BOT -->|"SSH"| RLY

    U2 -.->|"Direct VLESS+TLS"| VPN1
    U2 -.->|"Direct VLESS+TLS"| VPN2
    U2 ==>|"VLESS+Reality (port 443)"| RLY
    RLY ==>|"Forwarded Traffic"| VPN1
    RLY ==>|"Forwarded Traffic"| VPN2

    style Users fill:#e8f5e9,stroke:#4caf50,color:#000
    style Control fill:#e3f2fd,stroke:#2196f3,color:#000
    style Data fill:#fff3e0,stroke:#ff9800,color:#000
    style Relay fill:#fce4ec,stroke:#e91e63,color:#000
```

### Connection Modes

The platform supports two connection modes, selectable per-deployment:

```mermaid
flowchart LR
    subgraph Direct["Mode 1: Direct Connection"]
        direction LR
        C1["Client"] -->|"VLESS + TLS<br/>Port 10443"| V1["GCP VPN Node"]
        V1 --> I1["🌐 Internet"]
    end

    subgraph RelayMode["Mode 2: Reality Relay"]
        direction LR
        C2["Client"] -->|"VLESS + Reality<br/>Port 443 (looks like HTTPS)"| R["Relay<br/>(Yandex Cloud)"]
        R -->|"VLESS + TLS<br/>Internal tunnel"| V2["GCP VPN Node"]
        V2 --> I2["🌐 Internet"]
    end

    style Direct fill:#e8f5e9,stroke:#4caf50,color:#000
    style RelayMode fill:#fce4ec,stroke:#e91e63,color:#000
```

| | Direct Mode | Relay Mode |
|---|---|---|
| **Protocol** | VLESS + TLS (self-signed) | VLESS + Reality |
| **Port** | 10443 | 443 |
| **DPI Resistance** | Low | High |
| **Latency** | Lower (single hop) | Slightly higher (double hop) |
| **Use Case** | Unrestricted networks | Censored / restrictive networks |

### SSH Management Flow

The bot manages VPN clients entirely over SSH — no agents or daemons are required on VPN nodes:

```mermaid
sequenceDiagram
    participant U as 👤 User
    participant T as 📱 Telegram
    participant B as 🤖 Bot Server
    participant DB as 🗄️ PostgreSQL
    participant V as 🌐 VPN Node

    U->>T: /getkey → Select server
    T->>B: Callback: server=Stockholm
    B->>DB: Check subscription limits
    DB-->>B: OK (under max_keys)
    B->>V: SSH: xray-client-api.sh add <name>
    V-->>B: {"ok": true, "uuid": "..."}
    B->>B: Build VLESS link + QR code
    B->>DB: INSERT subscription record
    B->>T: Send key + QR + instructions
    T->>U: ✅ VPN key ready!
```

### Subscription Lifecycle

```mermaid
stateDiagram-v2
    [*] --> Requested: User clicks /getkey
    Requested --> Active: Key created on VPN node
    Active --> Warning3d: 3 days before expiry
    Warning3d --> Warning1d: 1 day before expiry
    Warning1d --> Expired: Expiration date reached
    Expired --> Removed: Key removed from VPN node
    Removed --> [*]

    Active --> ServerSwitch: User switches server
    ServerSwitch --> Active: Key migrated (time preserved)

    Active --> Deleted: User or admin deletes key
    Deleted --> [*]

    Active --> Extended: Admin extends subscription
    Extended --> Active

    Active --> Revoked: Admin revokes all keys
    Revoked --> [*]
```

---

## Quick Start

### Step 0 — Prerequisites

<details>
<summary><b>1. GCP Project</b></summary>

- Create a GCP project at [console.cloud.google.com](https://console.cloud.google.com)
- Enable the **Compute Engine API**
- Authenticate locally: `gcloud auth application-default login`
- Note your **Project ID** (not the project name)
</details>

<details>
<summary><b>2. SSH Key Pair</b></summary>

If you don't have one already:

```bash
ssh-keygen -t rsa -b 4096 -f ~/.ssh/id_rsa -N ""
```

Terraform uses this key to access VMs during provisioning.
</details>

<details>
<summary><b>3. Telegram Bot Token</b></summary>

1. Open [@BotFather](https://t.me/BotFather) in Telegram
2. Send `/newbot` and follow the prompts
3. Copy the **bot token** (format: `123456789:ABCdefGHIjklMNOpqrsTUVwxyz`)
</details>

<details>
<summary><b>4. Your Telegram User ID</b></summary>

1. Open [@userinfobot](https://t.me/userinfobot) in Telegram
2. Send `/start`
3. Copy your **numeric ID** (this becomes the bot owner / admin)
</details>

<details>
<summary><b>5. (Optional) Yandex Cloud for Relay</b></summary>

Only needed if you want the Reality relay:

1. Create a Yandex Cloud account
2. Create a service account with `editor` role
3. Generate a JSON key file: `yc iam key create --service-account-name <name> -o sa-key.json`
4. Note your **Cloud ID** and **Folder ID**
</details>

### Step 1 — Configure Terraform Backend

> **⚠️ Important:** [`terraform/providers.tf`](terraform/providers.tf) contains a GCS backend with `bucket = "YOUR_GCS_BUCKET"`. You **must** configure this before running `terraform init`.

**Option A** — Use your own GCS bucket:

```bash
# Create a bucket for Terraform state
gsutil mb gs://your-unique-bucket-name
```

Then edit `terraform/providers.tf` — set your bucket name:

```hcl
backend "gcs" {
  bucket = "your-unique-bucket-name"
  prefix = "phantom-vpn-state"
}
```

**Option B** — Use local state (simplest for getting started):

Remove or comment out the entire `backend "gcs"` block in `terraform/providers.tf`:

```hcl
# backend "gcs" {
#   bucket = "YOUR_GCS_BUCKET"
#   prefix = "phantom-vpn-state"
# }
```

### Step 2 — Create Your Configuration

```bash
cp terraform/terraform.tfvars.example terraform/terraform.tfvars
```

Edit `terraform/terraform.tfvars` — at minimum, set these values:

```hcl
# Required
project_id  = "your-gcp-project-id"       # GCP Project ID
ssh_user    = "your-username"              # SSH username for VM access

# Required for auto-provisioning (recommended)
telegram_bot_token = "123456789:ABC..."    # From @BotFather
telegram_owner_id  = "987654321"           # From @userinfobot

# Restrict SSH access to your IP (recommended)
allowed_ssh_cidrs = ["YOUR_PUBLIC_IP/32"]
```

Review the VPN regions and adjust as needed — see [Configuration Reference](#configuration-reference) for all available options.

### Step 3 — Deploy

```bash
terraform -chdir=terraform init
terraform -chdir=terraform plan     # Review what will be created
terraform -chdir=terraform apply    # Deploy everything
```

Terraform will output the server IPs and SSH commands when done.

### Step 4 — Start Using

Open your bot in Telegram and send `/start`. You'll see the main menu with a button to get your first VPN key.

```mermaid
flowchart TD
    START(["🚀 Start"]) --> S1["Step 1: Configure backend<br/><code>terraform/providers.tf</code>"]
    S1 --> S2["Step 2: Create config<br/><code>cp terraform.tfvars.example terraform.tfvars</code>"]
    S2 --> S3["Step 3: Deploy<br/><code>terraform init && terraform apply</code>"]

    S3 --> CHECK{"Bot token<br/>configured?"}
    CHECK -->|"Yes"| AUTO["Auto-provisioning<br/>Bot + VPN + Relay installed"]
    CHECK -->|"No"| MANUAL["Infrastructure only<br/>Run deploy.sh for software"]

    AUTO --> S4(["Step 4: Open Telegram → /start"])
    MANUAL --> DEPLOY["<code>./deploy.sh --init-bot IP USER</code><br/><code>./deploy.sh --init-vpn IP USER</code>"]
    DEPLOY --> S4

    style START fill:#e8f5e9,stroke:#4caf50,color:#000
    style S4 fill:#e8f5e9,stroke:#4caf50,color:#000
    style AUTO fill:#e3f2fd,stroke:#2196f3,color:#000
    style MANUAL fill:#fff3e0,stroke:#ff9800,color:#000
```

### Manual Installation (Without Terraform)

If you prefer to install software manually on existing servers:

```bash
# VPN node
scp scripts/install-vpn.sh xray-client-api.sh user@vpn-server:/tmp/
ssh user@vpn-server "sudo bash /tmp/install-vpn.sh"

# Relay (optional)
scp scripts/install-relay.sh scripts/relay-client-api.sh user@relay-server:/tmp/
ssh user@relay-server \
  "sudo VPN_SERVERS='{\"us-west2\":{\"ip\":\"1.2.3.4\",\"port\":10443}}' \
   RELAY_SNI='ya.ru' bash /tmp/install-relay.sh"

# Bot server
scp scripts/install-bot.sh bot/phantom_bot.py bot/requirements.txt \
    xray-client-api.sh user@bot-server:/tmp/
ssh user@bot-server \
  "sudo BOT_TOKEN='...' OWNER_ID='...' SSH_USER='user' bash /tmp/install-bot.sh"
```

### Updating Existing Servers

`deploy.sh` updates code and restarts services **without** regenerating certificates, Reality keys, or re-provisioning infrastructure:

```bash
./deploy.sh bot              # Update bot code
./deploy.sh vpn              # Update all VPN nodes
./deploy.sh vpn us-west2     # Update specific region
./deploy.sh relay            # Update relay
./deploy.sh all              # Update everything
```

Full re-install on a specific server:

```bash
./deploy.sh --init-bot   1.2.3.4 user
./deploy.sh --init-vpn   1.2.3.4 user
./deploy.sh --init-relay 1.2.3.4 user
```

---

## Configuration Reference

### Terraform Variables

#### Project

| Variable | Default | Description |
|---|---|---|
| `project_id` | *(required)* | GCP Project ID |
| `environment` | `"production"` | Environment name: `production`, `staging`, or `dev` |
| `name_prefix` | `"phantom"` | Prefix for all resource names |

#### SSH

| Variable | Default | Description |
|---|---|---|
| `ssh_user` | *(required)* | SSH username for VM access |
| `ssh_pub_key_path` | `"~/.ssh/id_rsa.pub"` | Path to SSH public key |
| `ssh_private_key_path` | `"~/.ssh/id_rsa"` | Path to SSH private key (used by provisioner) |
| `allowed_ssh_cidrs` | `[]` | CIDR ranges allowed for SSH (empty = closed from internet) |

#### Bot Server

| Variable | Default | Description |
|---|---|---|
| `bot_region` | `"us-central1"` | GCP region for bot + PostgreSQL |
| `bot_zone` | `"us-central1-a"` | GCP zone for bot server |
| `bot_machine_type` | `"e2-small"` | Machine type |
| `bot_disk_size_gb` | `20` | Boot disk size in GB |

#### VPN Servers

| Variable | Default | Description |
|---|---|---|
| `vpn_regions` | *(required)* | Map of regions — see [VPN Regions](#vpn-regions) below |
| `vpn_port` | `10443` | Xray VLESS listening port |
| `boot_image` | `ubuntu-2204-lts` | Boot disk image for all VMs |
| `boot_disk_type` | `"pd-balanced"` | Disk type: `pd-standard`, `pd-balanced`, `pd-ssd` |

#### Telegram Bot

| Variable | Default | Description |
|---|---|---|
| `telegram_bot_token` | `""` | Bot token — if set, enables auto-provisioning |
| `telegram_owner_id` | `""` | Owner Telegram ID — becomes admin |

> When both `telegram_bot_token` and `telegram_owner_id` are set, Terraform automatically installs all software on all servers. When empty, only infrastructure is created.

#### Yandex Cloud Relay (Optional)

| Variable | Default | Description |
|---|---|---|
| `relay_enabled` | `false` | Enable Reality relay |
| `relay_sni` | `"ya.ru"` | SNI domain for Reality camouflage |
| `yandex_cloud_id` | `""` | Yandex Cloud ID |
| `yandex_folder_id` | `""` | Yandex Cloud Folder ID |
| `yandex_sa_key_file` | `""` | Path to service account JSON key |
| `relay_zone` | `"ru-central1-a"` | Yandex Cloud zone |
| `relay_cores` | `2` | CPU cores |
| `relay_memory` | `2` | RAM in GB |
| `relay_disk_size` | `20` | Boot disk size in GB |
| `relay_ssh_user` | `"phantom"` | SSH user for relay |

### VPN Regions

Each entry in `vpn_regions` creates a GCP subnet + compute instance + Xray node:

```hcl
vpn_regions = {
  "europe-north2" = {
    zone         = "europe-north2-a"     # GCP zone (required)
    country_code = "se"                  # ISO 3166-1 alpha-2, lowercase (required)
    display_name = "Stockholm 🇸🇪"       # Shown in Telegram UI (optional)
    machine_type = "e2-small"            # Optional, default: e2-small
    disk_size_gb = 20                    # Optional, default: 20
    subnet_cidr  = "10.0.1.0/24"        # Optional, auto-derived if omitted
  }
}
```

> `country_code` must be lowercase (`us`, `se`, `fi`, `pl`, etc.). The bot uses it for flag emojis and fallback country labels.

### Relay Mode

```hcl
relay_enabled      = true
relay_sni          = "ya.ru"
yandex_cloud_id    = "your-cloud-id"
yandex_folder_id   = "your-folder-id"
yandex_sa_key_file = "~/.yandex/sa-key.json"
```

When relay mode is **enabled**:
- Clients receive Reality-based links pointing to the relay on port `443`
- VPN node firewall can be locked down to accept traffic from the relay IP only
- Traffic appears as standard HTTPS to the configured SNI domain

When relay mode is **disabled**:
- Clients connect directly to VPN nodes on port `10443`
- Links use VLESS+TLS with self-signed certificates

### Bot Admin Settings

These settings are configurable at runtime through the Telegram admin panel (`/admin` → Settings):

| Setting | Default | Description |
|---|---|---|
| `sub_days` | `30` | Subscription duration in days for new keys |
| `max_keys` | `2` | Maximum active keys per user |
| `warn_3d` | `1` (on) | Send warning 3 days before key expiry |
| `warn_1d` | `1` (on) | Send warning 1 day before key expiry |
| `check_interval` | `10800` (3h) | Expiration check interval in seconds (min 300) |
| `db_backup_interval` | `43200` (12h) | Automatic database backup interval in seconds |
| `db_backup_retention_days` | `30` | How many days to keep backups on disk (min 1) |
| `new_users_enabled` | `1` (on) | Allow new users to request keys (toggle to pause signups) |
| `welcome_text` | *(configurable)* | Welcome message shown when users open the bot |
| `mod_unlimited` | `1` (on) | Moderators get unlimited subscription duration |

---

## Bot Capabilities

### Role System

```mermaid
flowchart LR
    subgraph Roles
        USER["👤 User"]
        MOD["🛡 Moderator"]
        ADMIN["⚙️ Admin"]
    end

    USER -->|"Can"| U_ACTIONS["Get keys · View keys<br/>Switch servers · Delete keys<br/>View help"]
    MOD -->|"Can"| M_ACTIONS["Everything users can<br/>+ Unlimited subscriptions"]
    ADMIN -->|"Can"| A_ACTIONS["Everything mods can<br/>+ Grant/revoke keys<br/>+ Manage roles/bans<br/>+ Change settings<br/>+ View audit logs<br/>+ Backup/restore DB<br/>+ Broadcast messages<br/>+ Restart servers"]

    style USER fill:#e8f5e9,stroke:#4caf50,color:#000
    style MOD fill:#e3f2fd,stroke:#2196f3,color:#000
    style ADMIN fill:#fff3e0,stroke:#ff9800,color:#000
```

| Role | Access Level |
|---|---|
| **user** | Default role. Can get VPN keys (limited by `max_keys` and `sub_days`), view active keys, switch servers, delete keys, view connection guide |
| **mod** | Same as user but with unlimited subscription duration (when `mod_unlimited` is on) |
| **admin** | Full control. User management, key grant/revoke, role changes, ban/unban, settings, audit log, backups, broadcasts, server restarts. The Telegram owner ID is always admin |

### User Commands

| Command | Description |
|---|---|
| `/start` | Register and open the main menu |
| `/getkey` | Request a new VPN key — select a region, receive a VLESS link + QR code |
| `/mykey` | View all active keys with expiration, switch server, or delete |
| `/help` | Step-by-step connection guide with Hiddify download links |

### Admin Commands

| Command | Description |
|---|---|
| `/admin` | Open the full admin panel (inline keyboard UI) |
| `/grant <tg_id> [days]` | Issue a VPN key to any user by Telegram ID |
| `/revoke <tg_id>` | Revoke and remove all active keys from a user |
| `/role admin\|mod\|user <tg_id>` | Change a user's role |
| `/ban <tg_id>` | Ban a user (blocks all bot access) |
| `/unban <tg_id>` | Unban a user |

### Admin Panel Features

```mermaid
flowchart TD
    ADM["⚙️ Admin Panel"] --> STATS["📈 Statistics<br/><i>Users, keys, expirations,<br/>per-server breakdown</i>"]
    ADM --> USERS["👥 User Management<br/><i>Search, user cards,<br/>grant/revoke/extend</i>"]
    ADM --> KEYS["🔑 Key Management<br/><i>All active keys with<br/>region and expiry info</i>"]
    ADM --> ROLES["🛡 Roles & Access<br/><i>View admins/mods,<br/>change roles via command</i>"]
    ADM --> SETTINGS["⚙️ Bot Settings<br/><i>Toggle/edit all runtime<br/>settings from Telegram</i>"]
    ADM --> AUDIT["📋 Audit Log<br/><i>Last 25 admin actions<br/>with timestamps</i>"]
    ADM --> BACKUP["💾 Database Backup<br/><i>Create, import, browse<br/>archive with retention</i>"]
    ADM --> BROADCAST["📢 Broadcast<br/><i>Send message to all<br/>users with active VPN</i>"]
    ADM --> SERVERS["🔧 Servers<br/><i>Health status, client count,<br/>restart Xray remotely</i>"]

    USERS --> U_CARD["👤 User Card"]
    U_CARD --> U_GRANT["✅ Grant VPN"]
    U_CARD --> U_REVOKE["🚫 Revoke VPN"]
    U_CARD --> U_EXTEND["➕ Extend (+30d / +7d / +1d)"]
    U_CARD --> U_ROLE["🛡 Change Role"]
    U_CARD --> U_BAN["⛔ Ban / Unban"]

    BACKUP --> B_NOW["💾 Backup Now"]
    BACKUP --> B_IMPORT["📥 Import from JSON file"]
    BACKUP --> B_ARCHIVE["🗂 Browse Archive"]

    SERVERS --> S_RESTART["🔄 Restart Xray per node"]
    SERVERS --> S_STATUS["🟢/🔴 Live health status"]

    style ADM fill:#e3f2fd,stroke:#2196f3,color:#000
    style BACKUP fill:#e8f5e9,stroke:#4caf50,color:#000
    style USERS fill:#fff3e0,stroke:#ff9800,color:#000
    style SERVERS fill:#fce4ec,stroke:#e91e63,color:#000
```

### Automated Background Jobs

| Job | Default Interval | What It Does |
|---|---|---|
| **Expiration Check** | Every 3 hours | Deactivates expired keys, removes them from VPN nodes, sends 3-day and 1-day warnings to users |
| **Health Check** | Every 5 minutes | Pings every VPN node and relay via SSH, updates client counts, alerts owner on outages and recoveries |
| **Database Backup** | Every 12 hours | Full JSON export of all tables, saved to disk with configurable retention, old backups pruned automatically |

---

## Repository Structure

```text
phantom-vpn/
├── bot/
│   ├── phantom_bot.py          # Telegram bot — users, subscriptions, admin panel
│   └── requirements.txt        # Python dependencies
│
├── scripts/
│   ├── install-bot.sh          # Bot server provisioner (PostgreSQL + Python + systemd)
│   ├── install-vpn.sh          # VPN node provisioner (Xray + TLS certs + systemd)
│   ├── install-relay.sh        # Relay provisioner (Xray + Reality keys + systemd)
│   └── relay-client-api.sh     # JSON API for relay client & routing management
│
├── terraform/
│   ├── providers.tf            # GCP + Yandex Cloud + TLS provider config
│   ├── variables.tf            # All input variables with validation
│   ├── locals.tf               # Computed values: naming, CIDRs, server registry
│   ├── network.tf              # VPC + per-region subnets
│   ├── bot-server.tf           # GCP Compute Instance for the bot
│   ├── vpn-servers.tf          # Multi-region VPN nodes (for_each)
│   ├── relay-server.tf         # Optional Yandex Cloud relay module
│   ├── firewall.tf             # GCP firewall rules
│   ├── ssh_keys.tf             # ED25519 key pair generation
│   ├── provisioning-bot.tf     # Auto-provisioning: bot server
│   ├── provisioning-vpn.tf     # Auto-provisioning: VPN nodes
│   ├── provisioning-relay.tf   # Auto-provisioning: relay server
│   ├── outputs.tf              # Exported IPs, SSH commands, deploy helpers
│   ├── terraform.tfvars.example
│   └── modules/
│       └── yc-relay/           # Yandex Cloud relay module
│           ├── main.tf
│           ├── variables.tf
│           ├── outputs.tf
│           └── versions.tf
│
├── deploy.sh                   # Deployment helper (update code without re-provisioning)
├── xray-client-api.sh          # JSON API for VPN client management over SSH
├── .gitignore
└── README.md
```

---

## What Runs Where

### Bot Server (`/opt/phantom-vpn`)

| File | Purpose |
|---|---|
| `phantom_bot.py` | Telegram bot daemon |
| `requirements.txt` | Python dependencies |
| `xray-client-api.sh` | VPN client management API (called on VPN nodes via SSH) |
| `relay-client-api.sh` | Relay client management API (called on relay via SSH) |
| `venv/` | Python virtual environment |
| `.env` | Runtime configuration (tokens, DSN, paths) |
| `.ssh/bot_vpn_key` | ED25519 private key for SSH access to all servers |
| `servers.json` | Server registry — generated by Terraform |
| `logs/` | Application logs (logrotated daily, 7-day retention) |
| `backups/` | PostgreSQL JSON backups |

### VPN Node (`/usr/local/etc/xray`)

| File | Purpose |
|---|---|
| `config.json` | Xray VLESS inbound configuration with TLS |
| `server.env` | Endpoint IP, port, certificate paths |
| `server.crt` / `server.key` | Self-signed TLS certificate (ECDSA P-256, 10-year expiry) |
| `clients/clients.json` | Client metadata: names, UUIDs, timestamps |

### Relay Server (`/usr/local/etc/xray`)

| File | Purpose |
|---|---|
| `config.json` | Xray Reality inbound + per-region GCP outbound routes |
| `server.env` | Relay endpoint IP, SNI configuration |
| `reality.env` | Reality x25519 keypair + short ID |

---

## Operations

### Service Management

```bash
# Bot server
sudo systemctl status phantom-vpn
sudo systemctl restart phantom-vpn
journalctl -u phantom-vpn -f

# VPN nodes and relay
sudo systemctl status xray
sudo systemctl restart xray
journalctl -u xray -f
```

### Database Access

```bash
sudo -u postgres psql phantom_vpn
```

### Log Monitoring

```bash
tail -f /opt/phantom-vpn/logs/phantom.log
```

---

## Security

### Hardening Applied by Install Scripts

All install scripts (`install-bot.sh`, `install-vpn.sh`, `install-relay.sh`) apply:

- **UFW firewall** — deny all incoming by default, allow only required ports
- **fail2ban** — SSH brute force protection (auto-ban on repeated failures)
- **unattended-upgrades** — automatic security patches
- **ED25519 SSH keys** — Terraform-generated dedicated keypair for bot-to-server access
- **Restrictive permissions** — `600` on keys and env files, `440` on sudoers

### Network Security

```mermaid
flowchart LR
    subgraph Internet
        CLIENT["Client"]
        ATTACKER["Attacker"]
    end

    subgraph GCP_FW["GCP Firewall Rules"]
        FW_VPN["Port 10443/tcp<br/>VLESS traffic"]
        FW_SSH["Port 22/tcp<br/>SSH (restricted CIDRs)"]
    end

    subgraph Node["VPN Node"]
        UFW["UFW"]
        F2B["fail2ban"]
        XRAY["Xray"]
    end

    CLIENT -->|"Allowed"| FW_VPN --> UFW --> XRAY
    CLIENT -->|"Allowed"| FW_SSH --> UFW --> F2B
    ATTACKER -.->|"Blocked"| GCP_FW

    style Internet fill:#fff3e0,stroke:#ff9800,color:#000
    style GCP_FW fill:#e3f2fd,stroke:#2196f3,color:#000
    style Node fill:#e8f5e9,stroke:#4caf50,color:#000
```

### Port Overview

| Server | Port | Protocol | Purpose |
|---|---|---|---|
| Bot | 22/tcp | SSH | Admin access only |
| VPN Node | 10443/tcp | VLESS+TLS | VPN client traffic |
| VPN Node | 22/tcp | SSH | Bot + admin access |
| Relay | 443/tcp | VLESS+Reality | Client traffic (looks like HTTPS) |
| Relay | 22/tcp | SSH | Bot + admin access |

### Security Notes

- Direct VPN mode uses **self-signed TLS certificates** — clients connect with `allowInsecure=1`
- Reality relay avoids certificate issues entirely — traffic is indistinguishable from regular HTTPS
- Sensitive files (`.env`, keys, state files, credentials) are excluded via [`.gitignore`](.gitignore)
- **Always review commits before pushing** — ensure no secrets are included

---

## Data Model

```mermaid
erDiagram
    users {
        bigint tg_id PK
        text username
        text first_name
        text role
        boolean is_banned
        timestamptz created_at
        timestamptz updated_at
    }

    vpn_servers {
        text region PK
        text ip
        text country_code
        text zone
        text display_name
        boolean is_active
        timestamptz created_at
    }

    subscriptions {
        serial id PK
        bigint tg_id FK
        text client_name UK
        text uuid
        text vless_link
        text server_region FK
        timestamptz created_at
        timestamptz expires_at
        boolean is_active
        boolean warned_3d
        boolean warned_1d
    }

    settings {
        text key PK
        text value
    }

    audit_log {
        serial id PK
        timestamptz ts
        bigint actor_id
        text action
        text target
        text details
    }

    users ||--o{ subscriptions : "has"
    vpn_servers ||--o{ subscriptions : "hosts"
```

---

## Client API Reference

### `xray-client-api.sh` — VPN Nodes

JSON API executed over SSH on VPN nodes. All actions require root.

| Action | Arguments | Description |
|---|---|---|
| `add <name>` | Client name | Create a new client, generate UUID, add to Xray config, restart Xray |
| `import <name> <uuid>` | Client name + UUID | Upsert a client with a specific UUID (used during backup restore) |
| `remove <name>` | Client name | Remove client from Xray config and metadata, restart Xray |
| `list` | — | List all clients (name + UUID), excludes the relay internal client |
| `exists <name>` | Client name | Check if a client exists (returns `true`/`false`) |
| `info <name>` | Client name | Get the UUID for a specific client |
| `count` | — | Get total client count |

**Example usage:**

```bash
# Add a client
ssh user@vpn-node "sudo bash /opt/phantom-vpn/xray-client-api.sh add myuser"
# → {"ok":true,"name":"myuser","uuid":"xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"}

# List all clients
ssh user@vpn-node "sudo bash /opt/phantom-vpn/xray-client-api.sh list"
# → {"ok":true,"clients":[{"name":"myuser","uuid":"..."}]}

# Remove a client
ssh user@vpn-node "sudo bash /opt/phantom-vpn/xray-client-api.sh remove myuser"
# → {"ok":true,"name":"myuser","removed":true}
```

All responses are JSON with `"ok": true` on success or `"ok": false, "error": "..."` on failure.

### `relay-client-api.sh` — Relay Server

JSON API executed over SSH on the relay. All actions require root.

| Action | Arguments | Description |
|---|---|---|
| `add <name> <uuid> <region>` | Client + UUID + region tag | Add client to relay inbound + create routing rule to the region's GCP node |
| `remove <name>` | Client name | Remove client and associated routing rule from relay |
| `list` | — | List all relay clients |
| `count` | — | Get total client count |
| `get_reality_keys` | — | Return the Reality public key + short ID (used by bot for link generation) |

---

## Environment Variables

The bot reads configuration from `/opt/phantom-vpn/.env` (created automatically by install scripts):

| Variable | Default | Description |
|---|---|---|
| `BOT_TOKEN` | *(required)* | Telegram bot token from @BotFather |
| `OWNER_ID` | *(required)* | Telegram owner ID (becomes permanent admin) |
| `DB_DSN` | `postgresql://phantom_bot@localhost:5432/phantom_vpn` | PostgreSQL connection string |
| `SERVERS_JSON` | `/opt/phantom-vpn/servers.json` | Path to server registry JSON file |
| `SSH_KEY_PATH` | `/opt/phantom-vpn/.ssh/bot_vpn_key` | Path to ED25519 private key for SSH |
| `SSH_USER` | `phantom` | Default SSH user for server connections |
| `API_SCRIPT` | `/opt/phantom-vpn/xray-client-api.sh` | Path to VPN client API script |
| `RELAY_API_SCRIPT` | `/opt/phantom-vpn/relay-client-api.sh` | Path to relay client API script |
| `BACKUP_DIR` | `/opt/phantom-vpn/backups` | Directory for database backup files |
| `LOG_DIR` | `/opt/phantom-vpn/logs` | Directory for application log files |

> All paths have sensible defaults set by the install scripts. You only need to override them if you change the installation directory.

---

## Troubleshooting

### Bot won't start

```bash
# Check service status and recent logs
sudo systemctl status phantom-vpn
journalctl -u phantom-vpn -n 50 --no-pager
```

Common causes:
- `BOT_TOKEN` or `OWNER_ID` not set in `/opt/phantom-vpn/.env`
- PostgreSQL not running — `sudo systemctl start postgresql`
- Python dependencies missing — `sudo /opt/phantom-vpn/venv/bin/pip install -r /opt/phantom-vpn/requirements.txt`

### Key creation fails

```bash
# Test the client API directly on the VPN node
ssh user@vpn-node "sudo bash /opt/phantom-vpn/xray-client-api.sh list"
```

Common causes:
- SSH key not deployed or wrong permissions — check `/opt/phantom-vpn/.ssh/bot_vpn_key` is `chmod 600`
- Xray not running on VPN node — `sudo systemctl status xray`
- `jq` not installed on VPN node — `sudo apt install jq`

### Xray won't start

```bash
# Validate the config file
sudo /usr/local/bin/xray run -test -config /usr/local/etc/xray/config.json

# Check for port conflicts
sudo ss -tlnp | grep 10443

# View detailed error logs
journalctl -u xray -n 80 --no-pager
```

### Health check alerts

The bot pings servers every 5 minutes via SSH. If a server is unreachable, the owner gets a Telegram alert. Common causes:
- Server is down or rebooting (check GCP/Yandex console)
- SSH key mismatch — re-deploy with `./deploy.sh vpn`
- Firewall blocking SSH from the bot server

### Terraform errors

```bash
# GCS backend auth error
gcloud auth application-default login

# State out of sync
terraform -chdir=terraform refresh

# Import existing resource
terraform -chdir=terraform import <resource_address> <resource_id>
```

---

## Limitations

- The bot is implemented as a single Python module (not split into packages)
- No automated test suite in the repository yet
- User-facing Telegram UI is Russian by default
- Terraform provisioning assumes Ubuntu-based targets with SSH access
- Reality relay supports one SNI domain per instance

---

## Tech Stack

| Component | Technology |
|---|---|
| **Infrastructure** | Terraform (GCP + Yandex Cloud) |
| **VPN Protocol** | Xray VLESS + TLS / VLESS + Reality |
| **Bot Framework** | python-telegram-bot 20.x |
| **Database** | PostgreSQL 15+ |
| **SSH Client** | asyncssh |
| **QR Generation** | qrcode + Pillow |
| **Process Manager** | systemd |
| **Security** | UFW + fail2ban + unattended-upgrades |
