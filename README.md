# lsyncd-webui

**A live backup and synchronization system with a web interface.**

Keep two servers in sync without relying on manual backups or fixed backup schedules. lsyncd-webui continuously mirrors your files, lets you choose how individual folders are synchronized, and provides a web interface to monitor, verify and manage your backups.

Built with Unraid in mind, but compatible with any Linux host running Docker.

<p align="center">
  <img src="assets/icon.png" width="120" alt="lsyncd-webui logo">
</p>

---

> **Disclaimer:** This project is largely vibecoded. Though I check everything thoroughly and also use this tool myself everyday, bugs and rough edges may exist. Use at your own risk and keep backups of important data. Never expose this container directly to the internet. Only route traffic trough a vpn or use it locally. Contributions and feedback are welcome!<br><br>
All server names, addresses, usernames, URLs and filesystem paths shown in this README are illustrative placeholders. Replace them with values from your own environment before use.

## Overview

lsyncd-webui is a Docker-based backup and synchronization solution designed to keep a main server and a remote backup server in sync.

It combines three synchronization technologies:

- **Lsyncd** monitors filesystem events and automatically triggers synchronization when files change.
- **Rsync** efficiently transfers files and directories between the main server and backup server.
- **Unison** provides two-way synchronization, allowing changes to be synchronized between both servers.

A built-in web interface provides an overview of transfers, synchronization status, folder differences, storage usage and more.

## Features

- **Live synchronization (Lsyncd + Rsync)** – Automatically detect filesystem changes and transfer them within seconds.
- **Scheduled synchronization (Rsync)** – Synchronize selected folders at configurable intervals.
- **Two-way synchronization (Unison)** – Synchronize changes between both servers, with conflict detection and handling.
- **Deletion mirroring** – Mirror file deletions and renames, with the option to disable deletion mirroring.
- **Web interface** – Manage folders, settings, transfers and synchronization status from your browser.
- **Synchronization verification** – Compare files on both servers and identify differences.
- **Nightly full synchronization** – Catch changes that live synchronization may have missed.
- **Conflict handling** – Preserve conflicting files during two-way synchronization.
- **Folder exclusions** – Exclude individual files, patterns or directories from synchronization.
- **Transfer monitoring** – Monitor transfer speed, progress, queued changes and the last transferred file.
- **Performance testing** – Identify bottlenecks in networking, encryption and backup storage.
- **Automatic encryption optimization** – Select the fastest available SSH encryption cipher.
- **Optional encryption bypass over VPN** – Reduce CPU overhead when the connection is already encrypted by a VPN.
- **Backup cleanup** – Remove files from the backup that no longer exist on the main server.
- **Unraid support** – Ready-to-use Unraid Docker templates.
- **Docker Compose support** – Run on Unraid 8 or virtually any Linux Docker host.

## How it works

The system consists of two Docker containers running on separate servers.

```text
             MAIN SERVER                       BACKUP SERVER
     ┌──────────────────────────┐       ┌──────────────────────────┐
     │                          │       │                          │
     │      lsyncd-webui        │       │   lsyncd-webui-backup    │
     │                          │       │                          │
     │  Web interface           │       │  SSH server              │
     │                          │       │  Rsync receiver          │
     │  Lsyncd                  │       │                          │
     │  Rsync                   │       │  Backup storage          │
     │  Unison                  │       │                          │
     │                          │       │                          │
     │  Source folders          │       │  Destination folders     │
     │  (read-only by default)  │       │                          │
     └────────────┬─────────────┘       └────────────┬─────────────┘
                  │                                  │
                  └──────────── SSH / VPN ───────────┘
```

### Synchronization technologies

Each technology has a specific responsibility:

| Technology | Purpose |
|---|---|
| **Lsyncd** | Monitors filesystem changes and triggers synchronization automatically. |
| **Rsync** | Transfers files efficiently between the servers, including incremental updates. |
| **Unison** | Synchronizes changes in both directions and detects conflicting modifications. |
| **SSH** | Provides secure communication and authentication between the servers. |

### Main server

The main server runs the web interface and synchronization processes.

For live synchronization, Lsyncd monitors selected directories for filesystem events and invokes Rsync to transfer detected changes to the backup server.

Scheduled synchronization uses Rsync directly at configurable intervals.

Two-way synchronization uses Unison to compare both servers and synchronize changes in either direction.

The main server's source folders are mounted read-only by default. This ensures that one-way synchronization cannot modify the original data.

Two-way folders are the exception and require an additional read-write mount.

### Backup server

The backup server runs a lightweight SSH and Rsync receiver.

It accepts connections from the main server using an authorized SSH key and stores synchronized data in the configured backup directory.

The backup server also provides the remote filesystem access required by Unison for two-way synchronization.

---

## Synchronization modes

Each selected folder can be configured independently.

### Live — Lsyncd + Rsync

<sup>Near real-time, one-way synchronization</sup>

Lsyncd continuously monitors selected directories for filesystem changes using Linux inotify.

When a change is detected, Lsyncd triggers Rsync to transfer the affected files to the backup server.

- Near real-time synchronization.
- Efficient incremental file transfers.
- Automatic detection of file creation, modification and deletion.
- Optional deletion mirroring.
- One-way: main server → backup server.

This is the recommended mode for folders that should remain continuously synchronized.

### Scheduled — Rsync

<sup>Interval-based, one-way synchronization</sup>

Scheduled synchronization uses Rsync directly instead of continuously monitoring filesystem events.

Selected folders are synchronized at configurable intervals.

- Configurable synchronization intervals.
- Efficient incremental transfers.
- No continuous filesystem monitoring required.
- Useful for folders that don't require immediate synchronization.
- One-way: main server → backup server.

### Two-way — Unison

<sup>Bidirectional synchronization</sup>

Two-way synchronization uses Unison to synchronize files between both servers.

Unlike Rsync, Unison tracks previous synchronization states and can determine which files have changed on either side.

Changes made on the main server or backup server are transferred to the other.

- Changes on either server are synchronized.
- Both servers can act as the source of changes.
- Conflict detection and handling.
- Previous synchronization states are tracked.
- Requires read-write access to the selected source folders.

When conflicting changes occur, the conflicting versions are preserved rather than silently overwriting one another.

---

## Installation

### Requirements

- Two servers running Docker.
- A network connection between the main server and the backup server.
- TCP port `2222` accessible from the main server to the backup server.
- TCP port `2223` if using transfers without SSH encryption.
- A VPN connection such as WireGuard if the servers are located on different networks.

Both containers include their required dependencies. The host system does not need to install Lsyncd, Rsync, Unison, OpenSSH or Python separately.

### 1. Connect your servers

The main server must be able to reach the backup server.

If both servers are on the same network, you can use the backup server's local IP address.

If the servers are located at different sites, establish a VPN connection between them, preferably using WireGuard.

Test the connection from the main server:

```bash
ping -c 3 BACKUP-SERVER.example
```

Replace `BACKUP-SERVER.example` with the IP address of your backup server.

### 2. Install the backup server

#### Unraid 7

Download the Docker template:

```bash
wget -O /example/unraid/templates/lsyncd-webui-backup.xml https://raw.githubusercontent.com/OWNER/REPOSITORY/main/unraid/lsyncd-webui-backup.xml
```

Then:

1. Open **Docker** in Unraid.
2. Click **Add Container**.
3. Select `lsyncd-webui-backup` from the template dropdown.
4. Configure the container and click **Apply**.

| Setting | Value |
|---|---|
| Backup folder | Your backup destination, e.g. `/example/backup` |
| Config | `/example/config/lsyncd-webui-backup` |
| Main server key | Leave empty for now |
| SSH port | `2222` |

#### Unraid 8 / Docker Compose

Download `compose/backup-server.yml`, adjust the paths if necessary and start the container:

```bash
docker compose -f backup-server.yml up -d
```

### 3. Install the main server

#### Unraid 7

Download the Docker template:

```bash
wget -O /example/unraid/templates/lsyncd-webui.xml https://raw.githubusercontent.com/OWNER/REPOSITORY/main/unraid/lsyncd-webui-main.xml
```

Then:

1. Open **Docker** in Unraid.
2. Click **Add Container**.
3. Select `lsyncd-webui` from the template dropdown.
4. Configure the container and click **Apply**.

| Setting | Value |
|---|---|
| Storage (read-only) | `/example/storage` |
| Storage (read-write) | `/example/storage` (two-way folders only) |
| Config | `/example/config/lsyncd-webui` |
| Web UI port | `8484` |
| Web UI password | Optional, recommended |

The storage mapping should point to the directories you want the container to access. `/example/storage` is illustrative only; replace it with the appropriate host path in your environment.

The read-write mapping is only required for two-way synchronization.

#### Unraid 8 / Docker Compose

Use `compose/main-server.yml` and adjust the paths and settings for your environment.

### 4. Open the web interface

Open the following URL in your browser:

```text
http://MAIN-SERVER.example:8484
```

On Unraid, you can also open the interface directly through the container's WebUI button.

### 5. Configure the connection

1. Open **Settings** in the web interface.
2. Under SSH key, click **Copy key**.
3. On the backup server, edit the `lsyncd-webui-backup` container.
4. Paste the key into the **Main server key** field.
5. Apply the changes.
6. Return to the main server's web interface.
7. Enter the backup server's address, SSH port (`2222`), user (`EXAMPLE_USER`) and destination folder (`/example/backup`).
8. Click **Save**, then **Test connection**.

Once the connection is established, the main server is authorized to synchronize data to the backup server.

### 6. Select folders

1. Open the **Folders** tab.
2. Select the shares or subdirectories you want to synchronize.
3. Choose a synchronization mode for each folder.
4. Click **Save**.

An initial synchronization will begin.

You can monitor its progress from the Overview tab.

### 7. Verify the backup

Once synchronization has completed, open the **Overview** tab and click **Check**.

This compares the contents of both servers and identifies differences in files and directories.

Review the results to ensure the backup contains the expected data.

---

## The web interface

| Tab | Description |
|---|---|
| **Overview** | Transfer speed, last transferred file, live synchronization status, queued changes, task progress, storage statistics and comparison results. |
| **Folders** | Browse the source directory tree, select folders and configure synchronization modes. |
| **Excludes** | Configure patterns and paths to exclude from synchronization. |
| **Settings** | Configure the backup server, synchronization delay, deletion behavior, encryption, bandwidth limits, nightly synchronization, SSH keys and performance tests. |
| **Log** | View application, Lsyncd, Rsync and Unison logs. |

---

## Exclusions

Exclude files or directories from synchronization using the Excludes tab.

Patterns without a specific path apply to all selected folders.

Examples:

```text
*.tmp
cache/
```

Full paths can be used to exclude specific locations:

```text
/example/source/*/nginx/
/example/backup/temporary/
```

Exclusions are respected by synchronization and cleanup operations.

---

## Verification and cleanup

### Check

The Check function compares the contents of the main server and backup server.

It identifies differences and provides information about:

- Files and directories.
- File sizes and timestamps.
- Files that exist only on one server.
- Total folder sizes.
- Storage usage and available space.

Check is a non-destructive comparison operation. It does not modify the files being compared.

### Clean up

The Clean up function removes files from the backup server that are no longer present on the main server.

Cleanup can be performed per folder or across all eligible folders.

Excluded paths and two-way folders are left untouched. Folders that are empty on the main server are protected from cleanup to help prevent accidental deletion caused by missing disks or mounts.

**Always review your backup before performing cleanup operations.**

---

## Nightly full synchronization

Live synchronization relies on filesystem events and therefore cannot detect every possible change.

For example, files written directly to an Unraid disk or pool rather than through the monitored user shares may not trigger the expected filesystem events.

A nightly full synchronization provides an additional safety net by using Rsync to compare the source and destination and correct differences.

The nightly synchronization also helps recover changes missed while the backup server was offline.

---

## Performance

### Speed test

The built-in speed test helps identify the bottleneck limiting synchronization performance.

It measures:

| Test | Description |
|---|---|
| Network without SSH | Measures network throughput between the servers without SSH encryption. |
| Without encryption | Measures throughput through the containers without SSH encryption. |
| SSH encryption | Tests available encryption ciphers and selects the fastest. |
| Backup disk writes | Measures write performance on the backup storage. |

The results help determine whether performance is limited by the network, CPU encryption overhead or storage.

### Encryption

By default, transfers use SSH encryption.

If both servers are connected through an encrypted VPN such as WireGuard, you can optionally disable SSH encryption to reduce CPU overhead.

When encryption is disabled:

- Transfers use port `2223` instead of SSH.
- The connection still requires authentication using the main server's SSH key.
- The data itself is not encrypted by the containers.
- The VPN must provide the encryption.

**Never disable SSH encryption unless the connection is protected by a trusted encrypted network, such as a VPN.**

### Large shares and inotify

Lsyncd uses Linux inotify watches to monitor directories.

Large directory trees may require an increased system watch limit.

Check the current limit:

```bash
sysctl fs.inotify.max_user_watches
```

Temporarily increase it:

```bash
sysctl -w fs.inotify.max_user_watches=1048576
```

Example only: a persistent Linux sysctl configuration is normally stored in a system configuration directory. The following illustrates the file contents and location; replace the example location with the appropriate path for your distribution:

```bash
echo "fs.inotify.max_user_watches=1048576" | sudo tee /example/system-config/example-lsyncd-webui.conf
```

Apply the configuration using the appropriate system command for your distribution:

```bash
sudo sysctl --system
```

Folders configured for scheduled synchronization do not use live filesystem watches.

---

## Unraid and other Linux systems

`lsyncd-webui` is not dependent on the Unraid host operating system.

The containers include the required software and run independently of the host's Linux distribution.

- Unraid 7 uses the included Docker templates.
- Unraid 8 supports the included Docker Compose files.
- Other Linux distributions can use Docker Compose.

Unraid-specific functionality, such as share browsing and pool shortcut handling, is supported through the mounted filesystem structure.

---

## Updating

### Unraid

Open Docker, check for updates and apply the update.

### Docker Compose

```bash
docker compose pull
docker compose up -d
```

Configuration, keys and synchronization state are stored in the mounted configuration directory (shown as `/example/config` in examples) and persist across updates.

---

## Security

- The backup server only accepts the authorized main server SSH key.
- The backup server is restricted to the mounted backup directory.
- Main server source folders are mounted read-only by default.
- Only folders explicitly configured for two-way synchronization require write access on the main server.
- SSH host keys are verified after the initial connection.
- Transfers are encrypted using SSH unless encryption is explicitly disabled.
- The web interface does not have authentication by default. Set `WEBUI_PASSWORD` before allowing access from other users or networks.
- **Do not expose the web interface directly to the internet.** Use a VPN or another secure access method.

---

## Troubleshooting

| Problem | Solution |
|---|---|
| Connection test fails because the SSH key is refused | Copy the key from Settings and paste it into the backup container's Main server key field. |
| Connection test times out | Check network connectivity, VPN connectivity and whether port `2222` is accessible. |
| Host key changed | If the backup server was rebuilt or moved, verify the change and use Forget backup host key if appropriate. |
| A folder is empty and skipped | The folder is empty on the main server. Empty folders are skipped to help prevent accidental deletion of backup contents. |
| Backup contains more files than the main server | Run Check and use Clean up if the extra files are no longer needed. |
| Changes were not mirrored | Files written directly to disks or pools may bypass live filesystem monitoring. Run a full Rsync synchronization or wait for the nightly synchronization. |
| Watch limit reached | Increase `fs.inotify.max_user_watches` on the main server. |
| Synchronization is slower than expected | Run the speed test to identify the network, CPU or storage bottleneck. |
| Encryption: None cannot be saved | Update the backup container and ensure port `2223` is accessible. |
| Two-way synchronization cannot write to folders | Add the `/example/source-rw` mount to the main container. |
| Unraid share contents are missing | Configure the appropriate host-to-container storage mapping in the main container so the required shares are accessible. |
| Conflict file appears | Unison detected conflicting changes. Review the conflict copy before deleting it. |

---

## Environment variables

| Variable | Container | Default | Description |
|---|---|---|---|
| `ROLE` | Both | `main` | Container role: `main` or `backup`. |
| `WEBUI_PORT` | Main | `8484` | Web interface port. |
| `WEBUI_PASSWORD` | Main | Empty | Password for the web interface. Any username can be used. |
| `SSH_PORT` | Backup | `2222` | SSH port used for synchronization. |
| `PLAIN_PORT` | Backup | `2223` | Port for transfers without SSH encryption. Set to `0` to disable. |
| `AUTHORIZED_KEY` | Backup | Empty | Public key of the main server. |
| `TZ` | Both | `UTC` | Time zone used for scheduled synchronization. |
| `DATA_DIR` | Main | `/example/source` on Unraid, otherwise `/example/source` | Source directory. Only needed for unusual configurations. |
| `DATA_RW_DIR` | Main | `/example/source-rw` on Unraid, otherwise `/example/source-rw` | Read-write source directory for two-way synchronization. Only needed for unusual configurations. |

---

## Build from source

Every push to the `main` branch runs the tests and publishes the Docker image through GitHub Actions.

To build your own version:

1. Fork the repository.
2. Allow the GitHub Actions workflow to build and publish the image.
3. Make the package public under your GitHub Packages settings.
4. Update the image references in the Unraid templates and Docker Compose files to use your own image.

### Local build

Run the tests:

```bash
python3 -m unittest discover -s tests -v
```

Build the Docker image:

```bash
docker build -t lsyncd-webui .
```

---

## Development disclaimer

This project was almost entirely developed with AI (vibecoded). While efforts have been made to test and validate its functionality, bugs, unexpected behavior and rough edges may still exist.

Use at your own risk, and always maintain independent backups of important data.

Never expose this container directly to the internet. Only route traffic trough a vpn or use it locally.

Pull requests, bug reports and suggestions are welcome!

---

## Disclaimer

`lsyncd-webui` is provided as-is, without warranty of any kind.

Synchronization and backup operations can result in data loss, including through deletions, misconfiguration, software bugs or hardware failures.

Always maintain additional backups of important data and verify that your backup contains the files you expect.

The author cannot be held responsible for data loss, damage or other consequences resulting from the use of this software.

---

## License

This project is licensed under the [MIT License](LICENSE).
