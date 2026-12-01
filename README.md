# RECORD

RECORD is a lightweight document library for HTML, text, SQL, Word, and Excel files. It can run in two modes:

- **Local mode:** open `record.html` directly in Chrome or Edge and grant access to category folders through the File System Access API.
- **Remote mode:** run `server.py` and access the same interface over HTTP/HTTPS. Files are then managed through an authenticated Flask API on the Raspberry Pi.

The preferred deployed address is:

`https://record.shitikanthay.co.in`

The equivalent alias `https://report.shitikanthay.co.in` routes to the same application. `/login` is also supported and redirects to the main page after authentication.

## Features

- Separate HTML, Text, SQL, Word, and Excel tabs
- Multiple-file uploads with category-specific extension validation
- Nested folders and subfolders inside every file category
- **New file** button that creates an empty file of the active tab's type, with a user-chosen name, in the selected folder
- Folder-scoped browsing, filename filtering, and content search
- Checkbox selection for moving multiple files into another folder
- Duplicate-file confirmation before replacement
- File listing, content indexing, relevance search, and per-file filtering
- In-browser viewing for HTML, text, Word, CSV, and modern Excel files
- Editing for HTML and text-based records
- Confirmed deletion flow
- Light, dark, and high-contrast themes
- Persistent server-side file storage
- HTTP Basic authentication for the remote application and API

## Storage layout

Files are stored directly in category directories under the repository:

| Tab | Directory | Accepted extensions |
| --- | --- | --- |
| HTML | `html/` | `.html`, `.htm` |
| Text | `text/` | `.txt`, `.md`, `.markdown`, `.log`, `.csv`, `.json`, `.text`, `.sql`, `.xml`, `.yml`, `.yaml` |
| SQL | `sql/` | `.sql` |
| Word | `word/` | `.docx` |
| Excel | `excel/` | `.xlsx`, `.xlsm`, `.csv` |

Uploaded files survive application restarts and Raspberry Pi reboots because they are written to these directories, not held in browser or process memory.

Folders can be nested to any practical depth. Select an existing folder in the **Folder** control, use **New folder** to create a child folder, and then upload files into it. Selecting a folder limits the file filter and content search to that folder and its subfolders; choose **All folders** to search the entire active file-type tab. Results retain their relative folder path, so files with the same basename can exist in different folders.

### Creating a new file

Click **New file** on any tab to create an empty record without uploading one. The file is written to the folder currently selected in the **Folder** control (or to the top-level category directory when **All folders** or **No folder** is selected). Type a name in the dialog:

- If the name ends with an extension accepted by the active tab, it is kept as typed.
- Otherwise the tab's default extension is added: `.html` (HTML), `.txt` (Text), `.sql` (SQL), `.docx` (Word), or `.xlsx` (Excel). The dialog previews the final name before you confirm.
- Names containing `/`, `\`, or the characters `< > : " | ? *` are rejected, and a name already used in the target folder cannot be reused.

New HTML files start with a minimal page skeleton and text, SQL, and CSV files start empty. New Word and Excel files are minimal valid Office documents with an empty body or a single empty sheet. HTML, text, and SQL records open in the editor immediately after they are created. In remote mode the file is created through the same upload endpoint as manual uploads; in local mode it is written straight into the chosen directory.

### Folder selection and search

- **All folders** displays and searches every file in the active file-type tab.
- **No folder** displays and searches only files stored directly in the category directory, excluding files in folders and subfolders.
- Selecting a named folder displays and searches files in that folder and its subfolders.
- The filename-selection filter follows the same folder scope.
- Changing the selected folder clears the search-filter selection, but preserves files ticked for moving so a destination folder can be chosen after selecting the source files.
- Click **Set as default** to remember the current folder separately for the active file-type tab. The saved folder opens automatically on future visits in that browser.

The selected named folder or **No folder** is also the destination for uploads and moves. When **All folders** is selected, uploads and moves use **No folder** (the top-level category directory).

### Moving multiple files

1. Open the appropriate file-type tab.
2. Tick the checkbox beside each file that should be moved.
3. Choose the destination using the **Folder** selector.
4. Click **Move N selected here** and confirm the operation.

Moving preserves each filename and does not overwrite existing files. If the destination already contains a file with the same name—or multiple selected files share a name—the move is stopped and the source files remain in place.

## Local mode

Open `record.html` directly in Chrome or Edge. For each tab, select the corresponding directory when prompted. Folder handles are remembered in IndexedDB, although the browser may ask for permission again after a restart.

The optional `reveal-helper.py` process lets the **Go** button reveal a file in the operating system's file manager:

```bash
python3 reveal-helper.py
```

### Terminal panel (run Codex / Claude Code next to the records)

In local mode a real terminal is always docked on the right side of the page (hidden only on screens narrower than 800px). It needs the helper: until the helper is running the panel shows how to start it, and it connects by itself once it is. The terminal opens in the folder you are browsing: the active tab's directory (`html/`, `text/`, `sql/`, `word/`, `excel/`) plus the folder chosen in the **Folder** control (**All folders** and **No folder** both mean the tab's own directory). Switching tab or folder switches the terminal to that folder.

- The **codex** and **claude** buttons start that CLI in the current folder; **Restart** kills the shell and starts a fresh one.
- Every folder gets its own shell. A shell you have typed in keeps running when you browse elsewhere (and survives a page reload) and is shown again when you come back; an untouched shell is closed as soon as you leave its folder.
- `Ctrl+V` pastes, and `Ctrl+C` copies when text is selected (otherwise it interrupts as usual).
- Windows needs one extra package: `pip install pywinpty`. The shell is `powershell.exe` on Windows and `$SHELL` elsewhere; set `RECORD_TERMINAL_SHELL` to override.
- The panel is local-mode only. It is not available when the page is served by `server.py`.

The terminal is a shell on your machine, so the helper guards it: it listens only on `127.0.0.1`, every terminal request needs a random token that changes each time the helper starts and is only handed to the helper's own terminal page, and requests with a foreign `Host` header are refused. The embedding page can only tell it which tab folder to show.

## Remote mode

### Requirements

- Python 3.11 or newer
- Flask and Werkzeug
- Write permission to the category directories

Create a private `.env` file. It is intentionally ignored by Git:

```dotenv
RECORD_USERNAME=choose-a-username
RECORD_PASSWORD='choose-a-strong-password'
RECORD_PORT=8090
```

Start the server manually:

```bash
set -a
source .env
set +a
python3 server.py
```

The server listens on `127.0.0.1:8090` by default. All pages and API endpoints require HTTP Basic authentication. The maximum request size is 50 MB.

### systemd service

The included `record.service` runs the application as user `pi` and restarts it after failures:

```bash
sudo install -m 0644 record.service /etc/systemd/system/record.service
sudo systemctl daemon-reload
sudo systemctl enable --now record.service
```

Useful commands:

```bash
sudo systemctl status record.service
sudo systemctl restart record.service
sudo journalctl -u record.service -n 100 --no-pager
```

### Cloudflare Tunnel

`cloudflared-config.yml` documents the deployed ingress routes. Both RECORD hostnames forward to the same loopback-only application:

```yaml
- hostname: report.shitikanthay.co.in
  service: http://localhost:8090
- hostname: record.shitikanthay.co.in
  service: http://localhost:8090
```

The active tunnel on this Raspberry Pi reads `/home/pi/.cloudflared/config.yml`. After changing ingress configuration, validate and restart it:

```bash
cloudflared --config /home/pi/.cloudflared/config.yml tunnel ingress validate
sudo systemctl restart cloudflared.service
```

## HTTP API

All endpoints require the same HTTP Basic credentials as the web interface.

| Method | Endpoint | Purpose |
| --- | --- | --- |
| `GET` | `/api/files/<category>` | List files in a category |
| `GET` | `/api/files/<category>/<name>` | View or download a file |
| `POST` | `/api/files/<category>` | Upload one or more multipart `files` |
| `PUT` | `/api/files/<category>/<name>` | Update an HTML, text, or SQL file |
| `DELETE` | `/api/files/<category>/<name>` | Delete a file |
| `POST` | `/api/folders/<category>` | Create a folder or nested folder path |
| `POST` | `/api/move/<category>` | Move multiple selected files into a folder |

File endpoints accept nested relative paths. The folder endpoint expects JSON such as `{"path":"projects/2026"}`. The move endpoint accepts `{"files":["one.html","two.html"],"folder":"projects"}`. Upload requests may include a multipart `folder` field selecting the destination. The server independently validates category names, traversal-safe paths, filename safety, and extensions. Client-side `accept` filters are only a convenience and are not trusted for enforcement.

## Security notes

- Never commit `.env`; it contains the live credentials.
- The server binds only to loopback and is exposed through Cloudflare Tunnel.
- Uploaded filenames must be plain filenames without directory traversal characters.
- Only approved extensions can be uploaded to each category.
- Back up the category directories because deleting a record removes it from disk.
- Change credentials by editing `.env` and restarting `record.service`.

## Troubleshooting

- **Authentication prompt repeats:** verify the username/password in `.env`, then restart `record.service`.
- **502 from Cloudflare:** confirm `record.service` is active and listening on port 8090.
- **Public hostname returns 404:** confirm its ingress rule appears before the final `http_status:404` rule.
- **`DNS_PROBE_FINISHED_NXDOMAIN` on Windows:** verify public DNS with `nslookup record.shitikanthay.co.in 1.1.1.1`, then run `ipconfig /flushdns` from an Administrator terminal and restart the browser.
- **Public DNS works through `1.1.1.1`, but Windows applications still cannot resolve it:** set the active adapter's DNS servers to `1.1.1.1` and `8.8.8.8`, then run `Clear-DnsClientCache`. This changes only DNS resolution on that Windows computer; it does not alter router DHCP reservations, reserved device addresses, Wi-Fi settings, or other devices. Restore automatic DNS with `Set-DnsClientServerAddress -InterfaceAlias "Wi-Fi" -ResetServerAddresses`.
- **Test HTTPS independently of cached DNS:** run `curl.exe -4 -I --resolve record.shitikanthay.co.in:443:104.21.68.223 https://record.shitikanthay.co.in`. A `401 Unauthorized` response confirms that Cloudflare and RECORD are reachable and waiting for credentials.
- **Uploads fail:** check file extension, request size, directory permissions, and service logs.
- **Files disappear after switching tabs:** ensure the file was uploaded to the matching category and accepted extension.
- **Local folder controls are unavailable:** use Chrome or Edge and open `record.html` from disk.

## Key files

- `record.html` — complete browser interface and local/remote mode logic
- `server.py` — authenticated remote API and static page server
- `record.service` — systemd unit for automatic startup
- `cloudflared-config.yml` — Cloudflare Tunnel ingress configuration reference
- `reveal-helper.py` — optional local helper: file-manager integration and the terminal panel
- `vendor/xterm/` — bundled xterm.js (MIT) used by the terminal panel, so it works offline
