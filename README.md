# NexBridge v0.3.4 — Physical LAN Detection & Bash Command Workspace

NexBridge menghubungkan dashboard web pada HP/desktop dengan Python Agent di laptop Ubuntu. Dashboard mengelola proyek lokal di `~/Downloads`, package scripts, proses development, repository Git, dan Bash command blocks yang ditempel langsung dari HP.

## Quick start

```bash
npm install
npm run setup:lan
npm run qa:local
npm run start:lan
```

Tunggu `npm install` sampai selesai. Jika npm meminta persetujuan install scripts, periksa daftar lalu setujui paket tooling yang dikenal dan memang dipakai proyek, seperti `esbuild` dan `workerd`. Jangan membiarkan instalasi terhenti sebelum menjalankan QA.

Buka URL LAN yang dicetak launcher dari HP dan laptop pada Wi-Fi yang sama. Biarkan terminal launcher tetap berjalan.

Panduan lengkap: [`MULAI_DI_UBUNTU.md`](MULAI_DI_UBUNTU.md).

## Local Staging Agent (Ubuntu)

Untuk menghubungkan Agent lokal ke Dashboard/Relay Staging:

```bash
cd agent
./run.sh
```

Pemakaian pertama otomatis membuat `agent/.env` dengan permission privat dan berhenti agar kamu mengisi `NEXBRIDGE_AGENT_TOKEN`. Setelah token Staging diisi, jalankan kembali `./run.sh`. Tidak perlu menyalin `.env.example` secara manual.

Launcher memvalidasi mode dan hostname Relay Staging, mencegah sesi Agent duplikat untuk device ID yang sama, menyiapkan virtualenv/dependencies, lalu menghubungkan Agent lokal ke Relay. Panduan lengkap: [agent/STAGING-QUICKSTART.md](agent/STAGING-QUICKSTART.md).

**Batas arsitektur:** Staging memakai eksekusi langsung oleh Agent lokal agar alur Dashboard → Worker → Agent → localhost bisa dipulihkan tanpa service Production. Staging tidak memerlukan Project Store, Broker, atau Executor systemd Production. Jangan mengaktifkan layanan Production untuk memperbaiki Staging.

## Fitur v0.3.4

- Dashboard melakukan status handshake eksplisit dan polling status Agent setiap 3 detik selama WebSocket aktif (dan melanjutkan polling saat Agent offline).
- Worker dapat mengganti sesi Agent lama yang stale, tanpa meninggalkan dashboard dalam keadaan offline.
- Log Worker mencatat role/device ketika autentikasi WebSocket ditolak (tanpa mencatat token).
- Launcher mendeteksi IPv4 LAN dari interface fisik Wi-Fi/Ethernet, bukan hanya source route default yang bisa menunjuk ke VPN/Docker/bridge.
- Semua IPv4 LAN fisik aktif ditambahkan ke `allowedDevOrigins`; launcher mencetak URL untuk setiap alamat yang terdeteksi.
- `NEXBRIDGE_LAN_IP_OVERRIDE` tersedia untuk memilih alamat LAN tertentu secara eksplisit.
- Launcher membersihkan cache `.next` sebelum menjalankan dashboard agar variabel `NEXT_PUBLIC_*` terbaru selalu dikompilasi.

- **Project Manager:** mendeteksi folder langsung di bawah `~/Downloads` yang memiliki `package.json`.
- **Script Explorer:** mendeteksi framework, package manager npm/pnpm/Yarn/Bun, dependency state, dan package scripts.
- **Process Manager:** start, stop, restart, PID, exit code, dan output realtime untuk package scripts serta Bash script.
- **Git Manager:** branch/upstream, ahead/behind, staged/modified/untracked files, remotes, recent commits, fetch, pull, stage all, commit, push, dan switch branch.
- **Bash Paste Console:** paste satu blok perintah lengkap; mendukung multi-line, `&&`, `||`, `;`, pipe, redirect, `cd`, variable, command substitution, loop, conditional, dan heredoc.
- **Process output:** stdout/stderr Bash script dikirim realtime; proses panjang seperti `npm run dev` bisa dihentikan atau dijalankan ulang.
- **Paste convenience:** editor mendukung Ctrl+Enter/Cmd+Enter dan normalisasi Markdown fences serta prompt terminal umum.

## Contoh Command Console

Pilih `birthday-card`, lalu tempel satu blok seperti ini:

```bash
cd ~/Downloads/birthday-card && git pull --ff-only
npm install
npm run build && npm run lint
npm run dev
```

Seluruh blok dikirim sebagai satu Bash script. Bash menjalankan perintah secara berurutan sesuai operator dan newline yang kamu tulis. `npm run dev` akan tetap berjalan sebagai managed process sehingga log tampil realtime dan proses bisa dihentikan.

## Batasan eksekusi

Command Console v0.3.4 menjalankan Bash non-interaktif (`bash -c`) dengan stdin tertutup. Ini cocok untuk command block development yang dipaste, tetapi belum merupakan terminal PTY interaktif. Prompt password, `sudo` interaktif, editor terminal seperti `vim`, dan TUI yang menunggu input belum didukung.

## Keamanan — baca sebelum menggunakan

- Rilis ini ditujukan untuk satu pengguna pada Wi-Fi pribadi tepercaya. Jangan mengekspos port 3001/8787 ke internet.
- Dashboard prototype menggunakan bearer token yang tersedia di browser, dan koneksi LAN memakai HTTP/`ws://` tanpa TLS.
- Agent menemukan proyek satu tingkat di bawah `~/Downloads`; proyek harus berupa folder non-symlink dengan `package.json` reguler.
- Agent lokal Staging menjalankan package scripts, terminal commands, dan Bash blocks sebagai subprocess langsung dari akun Linux yang menjalankan Agent. Landlock tidak diterapkan pada jalur Staging sementara ini. Persetujuan lokal melalui terminal Agent tetap wajib; jangan gunakan Relay ini pada jaringan publik atau untuk repository/perintah yang tidak dipercaya. Akses eksekusi mengikuti seluruh permission akun Ubuntu.
- Jalankan hanya command dan repository yang kamu percaya. Periksa isi script sebelum menekan Run.
- Git menggunakan konfigurasi, credential helper, dan SSH agent milik Ubuntu. Siapkan kredensial dari terminal laptop terlebih dahulu.
- Proses dan output yang disimpan Agent bersifat sementara dan hilang saat Agent restart.
- Login/MFA, TLS, persistent audit, server-side approval, dan OS-level sandbox belum termasuk.

## QA

```bash
npm run qa:local
```

QA mencakup dependency preflight, ESLint, Next.js production build/TypeScript, bridge tests, Worker/TOML syntax checks, dan Python Agent tests.
