"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createRequestId, resolveWebSocketUrl } from "@/lib/bridge-utils.mjs";

type Folder = { name: string };
type ProjectScript = { name: string; command: string };
type Project = {
  name: string;
  package_name: string;
  framework: string;
  package_manager: "npm" | "pnpm" | "yarn" | "bun";
  dependencies_installed: boolean;
  scripts: ProjectScript[];
};
type GitRemote = { name: string; url: string; kind: string };
type GitStatus = {
  project: string;
  is_git: boolean;
  error?: boolean;
  message?: string;
  branch?: string;
  upstream?: string | null;
  ahead?: number;
  behind?: number;
  staged?: string[];
  modified?: string[];
  untracked?: string[];
  remotes?: GitRemote[];
  recent_commits?: string[];
};
type ManagedProcess = {
  process_id: string;
  project: string;
  script: string;
  package_manager: string;
  command: string;
  cwd: string;
  pid: number;
  started_at: string;
  status: "running" | "stopping" | "stopped" | "completed" | "failed";
  exit_code: number | null;
  kind?: "script" | "terminal" | "shell";
};
type BridgeMessage = {
  type: string;
  request_id?: string;
  folders?: Folder[];
  projects?: Project[];
  processes?: ManagedProcess[];
  process_id?: string;
  project?: string;
  script?: string;
  package_manager?: string;
  command?: string;
  cwd?: string;
  pid?: number;
  started_at?: string;
  status?: ManagedProcess["status"];
  exit_code?: number | null;
  line?: string;
  name?: string;
  message?: string;
  is_git?: boolean;
  branch?: string;
  upstream?: string | null;
  ahead?: number;
  behind?: number;
  staged?: string[];
  modified?: string[];
  untracked?: string[];
  remotes?: GitRemote[];
  recent_commits?: string[];
  action?: string;
  success?: boolean;
  output?: string;
  kind?: "script" | "terminal" | "shell";
};

const CONFIGURED_WS_URL = process.env.NEXT_PUBLIC_BRIDGE_WS_URL ?? "";
const DEVICE_ID = process.env.NEXT_PUBLIC_BRIDGE_DEVICE_ID ?? "ubuntu-main";
const DASHBOARD_TOKEN = process.env.NEXT_PUBLIC_BRIDGE_DASHBOARD_TOKEN ?? "";

function scriptCommand(project: Project, script: string) {
  return `${project.package_manager} run ${script}`;
}

function formatElapsed(startedAt: string, now: number) {
  const started = Date.parse(startedAt);
  if (!Number.isFinite(started)) return "Duration unavailable";
  const totalSeconds = Math.max(0, Math.floor((now - started) / 1000));
  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const seconds = totalSeconds % 60;
  if (hours > 0) return `${hours}h ${minutes}m ${seconds}s`;
  if (minutes > 0) return `${minutes}m ${seconds}s`;
  return `${seconds}s`;
}

function statusText(status: ManagedProcess["status"]) {
  if (status === "running") return "RUNNING";
  if (status === "stopping") return "STOPPING";
  if (status === "stopped") return "STOPPED";
  if (status === "completed") return "COMPLETED";
  return "FAILED";
}

export default function Home() {
  const socket = useRef<WebSocket | null>(null);
  const [status, setStatus] = useState<"connecting" | "online" | "offline">(CONFIGURED_WS_URL && DASHBOARD_TOKEN ? "connecting" : "offline");
  const [folders, setFolders] = useState<Folder[]>([]);
  const [projects, setProjects] = useState<Project[]>([]);
  const [processes, setProcesses] = useState<ManagedProcess[]>([]);
  const [logs, setLogs] = useState<Record<string, string[]>>({});
  const [folderName, setFolderName] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<{ kind: "success" | "error" | "info"; text: string } | null>(
    CONFIGURED_WS_URL && DASHBOARD_TOKEN ? null : { kind: "error", text: "Konfigurasi dashboard belum lengkap. Jalankan npm run setup:lan, lalu restart NexBridge." },
  );
  const [lastUpdated, setLastUpdated] = useState("");
  const [activeTab, setActiveTab] = useState<"projects" | "processes" | "folders" | "git" | "console">("projects");
  const [selectedProject, setSelectedProject] = useState("");
  const selectedProjectRef = useRef(selectedProject);

  useEffect(() => {
    selectedProjectRef.current = selectedProject;
  }, [selectedProject]);
  const [gitStatus, setGitStatus] = useState<GitStatus | null>(null);
  const gitStatusRequestId = useRef<string | null>(null);
  const gitStatusTimeout = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [gitOutput, setGitOutput] = useState("");
  const [commitMessage, setCommitMessage] = useState("");
  const [branchName, setBranchName] = useState("");
  const [terminalCommand, setTerminalCommand] = useState("");

  const send = useCallback((payload: object) => {
    if (!socket.current || socket.current.readyState !== WebSocket.OPEN) {
      setNotice({ kind: "error", text: "Laptop belum terhubung. Pastikan NexBridge Agent sedang berjalan." });
      return false;
    }
    socket.current.send(JSON.stringify(payload));
    return true;
  }, []);

  const requestGitStatus = (project: string) => {
    const request_id = createRequestId();
    gitStatusRequestId.current = request_id;
    if (gitStatusTimeout.current) clearTimeout(gitStatusTimeout.current);
    setGitStatus(null);
    gitStatusTimeout.current = setTimeout(() => {
      if (gitStatusRequestId.current !== request_id) return;
      gitStatusRequestId.current = null;
      gitStatusTimeout.current = null;
      setGitStatus({ project, is_git: false, error: true, message: "Agent tidak merespons permintaan status Git dalam 20 detik. Periksa koneksi Agent lalu coba lagi." });
    }, 20000);
    if (!send({ type: "git_status", request_id, project })) {
      gitStatusRequestId.current = null;
      if (gitStatusTimeout.current) clearTimeout(gitStatusTimeout.current);
      gitStatusTimeout.current = null;
      setGitStatus({ project, is_git: false, error: true, message: "Laptop belum terhubung. Pastikan NexBridge Agent sedang berjalan." });
    }
  };

  const refreshAll = useCallback(() => {
    send({ type: "list_projects", request_id: createRequestId() });
    send({ type: "list_processes", request_id: createRequestId() });
    send({ type: "list_folders", request_id: createRequestId() });
  }, [send]);

  useEffect(() => {
    const wsUrl = resolveWebSocketUrl(CONFIGURED_WS_URL, typeof window === "undefined" ? undefined : window.location);
    if (!wsUrl || !DASHBOARD_TOKEN) return;

    let retry: ReturnType<typeof setTimeout> | undefined;
    let handshakeTimeout: ReturnType<typeof setTimeout> | undefined;
    let statusPoll: ReturnType<typeof setInterval> | undefined;
    let disposed = false;

    const connect = () => {
      if (disposed) return;
      setStatus("connecting");
      let ws: WebSocket;
      try {
        const endpoint = `${wsUrl}/ws/${encodeURIComponent(DEVICE_ID)}?role=dashboard&token=${encodeURIComponent(DASHBOARD_TOKEN)}`;
        ws = new WebSocket(endpoint);
      } catch {
        setStatus("offline");
        setNotice({ kind: "error", text: "Alamat WebSocket tidak valid. Periksa konfigurasi relay." });
        retry = setTimeout(connect, 3000);
        return;
      }
      socket.current = ws;
      let receivedAgentStatus = false;
      let lastAgentState: "online" | "offline" | null = null;

      const requestStatus = () => {
        if (ws.readyState !== WebSocket.OPEN) return;
        ws.send(JSON.stringify({ type: "get_status", request_id: createRequestId() }));
      };

      ws.onopen = () => {
        setStatus("connecting");
        setNotice({ kind: "info", text: "Relay terhubung. Memverifikasi koneksi Agent…" });
        requestStatus();
        // Keep polling while connected. This recovers if the one-time status
        // push was lost and also detects an Agent that starts after the UI.
        statusPoll = setInterval(requestStatus, 3000);
        handshakeTimeout = setTimeout(() => {
          if (!disposed && ws.readyState === WebSocket.OPEN && !receivedAgentStatus) {
            setStatus("offline");
            setNotice({ kind: "error", text: "Relay tersambung, tetapi status Agent tidak terjawab. Periksa log Worker dan Agent." });
            try { ws.close(4000, "Agent status handshake timeout"); } catch { /* reconnect below */ }
          }
        }, 10000);
      };

      ws.onmessage = (event) => {
        let data: BridgeMessage;
        try { data = JSON.parse(String(event.data)); } catch { return; }

        if (data.type === "agent_status") {
          receivedAgentStatus = true;
          if (handshakeTimeout) clearTimeout(handshakeTimeout);
          if (data.message === "online") {
            if (statusPoll) clearInterval(statusPoll);
            setStatus("online");
            setNotice({ kind: "info", text: "Laptop online. Memuat proyek dan proses…" });
            // Refresh only on a state transition. The Agent's status is also
            // queried explicitly after WS open, so a missed push cannot strand
            // the dashboard in CONNECTING.
            if (lastAgentState !== "online") {
              send({ type: "list_projects", request_id: createRequestId() });
              send({ type: "list_processes", request_id: createRequestId() });
              send({ type: "list_folders", request_id: createRequestId() });
            }
            lastAgentState = "online";
          } else {
            if (!statusPoll) statusPoll = setInterval(requestStatus, 3000);
            setStatus("offline");
            if (lastAgentState !== "offline") {
              setFolders([]);
              setProjects([]);
              setProcesses([]);
              setNotice({ kind: "info", text: "Relay dapat dijangkau, tetapi Python Agent belum online. Dashboard akan terus memeriksa koneksi." });
            }
            lastAgentState = "offline";
          }
        }

        if (data.type === "folder_list") {
          setFolders(Array.isArray(data.folders) ? data.folders : []);
          setLastUpdated(new Date().toLocaleTimeString());
          setBusy(false);
        }
        if (data.type === "folder_created") {
          setNotice({ kind: "success", text: `Folder “${data.name}” berhasil dibuat.` });
          setFolderName("");
          setBusy(false);
          send({ type: "list_folders", request_id: createRequestId() });
        }
        if (data.type === "projects_list") {
          const nextProjects = Array.isArray(data.projects) ? data.projects : [];
          setProjects(nextProjects);
          setSelectedProject((current) => current || nextProjects[0]?.name || "");
          setNotice(null);
        }
        if (data.type === "git_status" && data.request_id === gitStatusRequestId.current) {
          gitStatusRequestId.current = null;
          if (gitStatusTimeout.current) clearTimeout(gitStatusTimeout.current);
          gitStatusTimeout.current = null;
          setGitStatus({
            project: data.project ?? "",
            is_git: Boolean(data.is_git),
            message: data.message,
            branch: data.branch,
            upstream: data.upstream,
            ahead: data.ahead,
            behind: data.behind,
            staged: data.staged ?? [],
            modified: data.modified ?? [],
            untracked: data.untracked ?? [],
            remotes: data.remotes ?? [],
            recent_commits: data.recent_commits ?? [],
          });
        }
        if (data.type === "git_result") {
          setGitOutput(data.output ?? "");
          setNotice({ kind: data.success ? "success" : "error", text: data.success ? `Git ${data.action} berhasil.` : `Git ${data.action} gagal (exit ${data.exit_code}).` });
        }
        if (data.type === "processes_list") {
          setProcesses(Array.isArray(data.processes) ? data.processes : []);
          // The Agent replays a bounded log tail immediately after this list.
          // Reset first so manual refreshes replace the tail instead of duplicating it.
          setLogs({});
        }
        if (data.type === "process_started") {
          const item: ManagedProcess = {
            process_id: data.process_id ?? "",
            project: data.project ?? "",
            script: data.script ?? "",
            package_manager: data.package_manager ?? "npm",
            command: data.command ?? "",
            cwd: data.cwd ?? "",
            pid: data.pid ?? 0,
            started_at: data.started_at ?? new Date().toISOString(),
            status: "running",
            exit_code: null,
            kind: data.kind ?? "script",
          };
          setProcesses((current) => [item, ...current.filter((entry) => entry.process_id !== item.process_id)]);
          setActiveTab(item.kind === "shell" ? "console" : "processes");
          setNotice({ kind: "success", text: `${item.kind === "shell" ? "Bash script" : item.command} dijalankan pada ${item.project}.` });
        }
        if (data.type === "process_log" && data.process_id) {
          const processId = data.process_id;
          setLogs((current) => ({
            ...current,
            [processId]: [...(current[processId] ?? []), data.line ?? ""].slice(-120),
          }));
        }
        if (data.type === "process_exit" && data.process_id) {
          setProcesses((current) => current.map((item) => item.process_id === data.process_id
            ? { ...item, status: data.status ?? (data.exit_code === 0 ? "completed" : "failed"), exit_code: data.exit_code ?? null }
            : item));
        }
        if (data.type === "process_stopped" && data.process_id) {
          setProcesses((current) => current.map((item) => item.process_id === data.process_id ? { ...item, status: "stopped" } : item));
          setNotice({ kind: "success", text: "Proses berhasil dihentikan." });
        }
        if (data.type === "error") {
          setBusy(false);
          if (data.request_id && data.request_id === gitStatusRequestId.current) {
            gitStatusRequestId.current = null;
            if (gitStatusTimeout.current) clearTimeout(gitStatusTimeout.current);
            gitStatusTimeout.current = null;
            setGitStatus({
              project: selectedProjectRef.current,
              is_git: false,
              error: true,
              message: data.message ?? "Agent gagal membaca status repository Git.",
            });
          }
          setNotice({ kind: "error", text: data.message ?? "Operasi gagal." });
        }
      };

      ws.onclose = (event) => {
        if (handshakeTimeout) clearTimeout(handshakeTimeout);
        if (statusPoll) clearInterval(statusPoll);
        if (socket.current === ws) socket.current = null;
        if (!disposed) {
          setStatus("offline");
          setNotice({ kind: "error", text: event.code === 1000 ? "Koneksi NexBridge ditutup." : `Koneksi relay terputus (kode ${event.code}). Mencoba menghubungkan ulang…` });
          retry = setTimeout(connect, 3000);
        }
      };

      ws.onerror = () => {
        setNotice({ kind: "error", text: "WebSocket gagal. Periksa jaringan dan Worker laptop." });
        try { ws.close(); } catch { /* ignore close errors */ }
      };
    };

    connect();
    return () => {
      disposed = true;
      if (retry) clearTimeout(retry);
      if (handshakeTimeout) clearTimeout(handshakeTimeout);
      if (statusPoll) clearInterval(statusPoll);
      if (gitStatusTimeout.current) clearTimeout(gitStatusTimeout.current);
      gitStatusTimeout.current = null;
      gitStatusRequestId.current = null;
      socket.current?.close();
      socket.current = null;
    };
  }, [send]);

  const sortedProcesses = useMemo(() => [...processes].sort((a, b) => b.started_at.localeCompare(a.started_at)), [processes]);
  const latestTerminalProcess = sortedProcesses.find((item) => (item.kind === "terminal" || item.kind === "shell") && item.project === selectedProject) ?? null;
  const runningCount = processes.filter((item) => item.status === "running" || item.status === "stopping").length;
  const [clockNow, setClockNow] = useState(() => Date.now());

  useEffect(() => {
    if (runningCount === 0) return;
    const interval = setInterval(() => setClockNow(Date.now()), 1000);
    return () => clearInterval(interval);
  }, [runningCount]);

  const runScript = (project: Project, script: ProjectScript) => {
    const command = scriptCommand(project, script.name);
    const approved = window.confirm(
      `Jalankan script proyek?\n\nProyek: ${project.name}\nDirektori: ~/Downloads/${project.name}\nPerintah: ${command}\n\nScript package.json dapat menjalankan kode arbitrer dari proyek. Jalankan hanya proyek yang kamu percaya.`,
    );
    if (!approved) return;
    send({ type: "run_script", request_id: createRequestId(), project: project.name, script: script.name });
  };

  const stopProcess = (item: ManagedProcess) => {
    if (!window.confirm(`Hentikan proses ${item.command} pada ${item.project}?`)) return;
    send({ type: "stop_process", request_id: createRequestId(), process_id: item.process_id });
    setProcesses((current) => current.map((entry) => entry.process_id === item.process_id ? { ...entry, status: "stopping" } : entry));
  };

  const restartProcess = (item: ManagedProcess) => {
    if (!window.confirm(`Restart ${item.command} pada ${item.project}?`)) return;
    send({ type: "restart_process", request_id: createRequestId(), process_id: item.process_id, approved: true });
    setProcesses((current) => current.map((entry) => entry.process_id === item.process_id ? { ...entry, status: "stopping" } : entry));
  };

  const selectProjectAndTab = (project: string, tab: "git" | "console") => {
    setSelectedProject(project);
    setActiveTab(tab);
    if (tab === "git") {
      requestGitStatus(project);
    }
  };

  const refreshGit = () => {
    if (!selectedProject) return;
    requestGitStatus(selectedProject);
  };

  const runGitAction = (action: string) => {
    if (!selectedProject) return;
    const mutating = ["fetch", "pull", "push", "stage_all", "commit", "checkout"].includes(action);
    const branch = branchName.trim();
    const message = commitMessage.trim();
    if (action === "commit" && !message) {
      setNotice({ kind: "error", text: "Isi pesan commit terlebih dahulu." });
      return;
    }
    if (action === "checkout" && !branch) {
      setNotice({ kind: "error", text: "Isi nama branch yang ingin dipilih." });
      return;
    }
    const descriptions: Record<string, string> = {
      fetch: "Mengambil update remote (fetch --prune)",
      pull: "Menarik perubahan dari remote ke working tree (pull --ff-only)",
      push: "Mengirim commit lokal ke remote GitHub",
      stage_all: "Menambahkan seluruh perubahan ke staging (git add --all)",
      commit: `Membuat commit: ${message}`,
      checkout: `Berpindah ke branch: ${branch}`,
    };
    if (mutating && !window.confirm(`Konfirmasi operasi Git

Proyek: ${selectedProject}
${descriptions[action] ?? action}

Pastikan repository dan branch sudah benar.`)) return;
    send({ type: "git_action", request_id: createRequestId(), project: selectedProject, action, approved: mutating, message, branch });
  };

  const runShellScript = (event: React.FormEvent) => {
    event.preventDefault();
    const script = terminalCommand.trim();
    if (!selectedProject || !script) return;
    if (script.length > 16000) {
      setNotice({ kind: "error", text: "Script terlalu panjang. Batasnya 16.000 karakter." });
      return;
    }
    const lineCount = script.split(/\r?\n/).filter((line) => line.trim()).length;
    const preview = script.length > 2200 ? `${script.slice(0, 2200)}\n… [preview dipotong; script lengkap akan dijalankan]` : script;
    const approved = window.confirm(
      `Jalankan Bash script pada proyek?\n\nProyek: ${selectedProject}\nDirektori awal: ~/Downloads/${selectedProject}\nBaris perintah: ${lineCount}\n\n${preview}\n\nPERINGATAN: Ini shell Bash sungguhan dengan hak akses akun Ubuntu kamu. Shell chaining, pipe, redirect, cd, dan perintah arbitrer akan dieksekusi. Perintah dapat mengubah atau menghapus file di luar proyek. Jalankan hanya script yang kamu pahami dan percayai. Lanjutkan?`,
    );
    if (!approved) return;
    send({ type: "run_shell_script", request_id: createRequestId(), project: selectedProject, script, approved: true });
    setTerminalCommand("");
  };

  const handleConsoleKeyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
      event.preventDefault();
      event.currentTarget.form?.requestSubmit();
    }
  };

  const createFolder = (event: React.FormEvent) => {
    event.preventDefault();
    const clean = folderName.trim();
    if (!/^[a-zA-Z0-9._ -]{1,64}$/.test(clean) || clean === "." || clean === "..") {
      setNotice({ kind: "error", text: "Gunakan 1–64 karakter: huruf, angka, titik, spasi, _ atau -." });
      return;
    }
    setBusy(true);
    if (!send({ type: "create_folder", request_id: createRequestId(), name: clean })) setBusy(false);
  };

  const refresh = () => {
    setNotice(null);
    refreshAll();
  };

  return (
    <main className="app-shell">
      <aside className="sidebar">
        <a className="brand" href="#top"><span className="brand-mark">N</span><span>Nex<span className="brand-light">Bridge</span><small>REMOTE DEVELOPMENT</small></span></a>
        <div className="side-label">WORKSPACE</div>
        <button className={`nav-item ${activeTab === "projects" ? "active" : ""}`} onClick={() => setActiveTab("projects")}><span className="nav-mark" aria-hidden="true">P</span><span>Projects</span><b>{projects.length}</b></button>
        <button className={`nav-item ${activeTab === "git" ? "active" : ""}`} onClick={() => { setActiveTab("git"); refreshGit(); }}><span className="nav-mark" aria-hidden="true">G</span><span>Git Manager</span></button>
        <button className={`nav-item ${activeTab === "console" ? "active" : ""}`} onClick={() => setActiveTab("console")}><span className="nav-mark nav-mark-terminal" aria-hidden="true">&gt;_</span><span>Command Console</span></button>
        <button className={`nav-item ${activeTab === "processes" ? "active" : ""}`} onClick={() => setActiveTab("processes")}><span className="nav-mark" aria-hidden="true">R</span><span>Processes</span><b>{runningCount}</b></button>
        <button className={`nav-item ${activeTab === "folders" ? "active" : ""}`} onClick={() => setActiveTab("folders")}><span className="nav-mark" aria-hidden="true">D</span><span>Downloads</span><b>{folders.length}</b></button>
        <div className="sidebar-bottom"><div className="security-card"><span className="security-mark">⌑</span><strong>Local-first execution</strong><p>Scripts run on your Ubuntu laptop, inside an approved project folder.</p></div><div className="profile"><div className="avatar">N</div><div><strong>Personal workspace</strong><small>Ubuntu · Single device</small></div></div></div>
      </aside>

      <section className="main-area" id="top">
        <header className="topbar"><div><span className="breadcrumb">Workspace <i>/</i> {activeTab === "projects" ? "Projects" : activeTab === "processes" ? "Processes" : activeTab === "folders" ? "Downloads" : activeTab === "git" ? "Git Manager" : "Command Console"}</span></div><div className="top-right"><span className="secure-pill"><i /> Local agent connection</span><div className="top-avatar">N</div></div></header>
        <div className="content">
          <div className="eyebrow">PERSONAL REMOTE DEVELOPMENT <span>•</span> V0.3.4</div>
          <div className="hero-row"><div><h1>Your projects,<br /><em>ready to run.</em></h1><p className="subtitle">Discover projects, synchronize local Git repositories, and run approved project commands from your phone.</p></div><div className="hero-orb"><div className="orb-core">N</div><span className="orb-dot dot-one"/><span className="orb-dot dot-two"/><span className="orb-dot dot-three"/></div></div>

          <section className="device-card"><div className="device-icon"><svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4" width="18" height="13" rx="2"/><path d="M8 21h8M12 17v4M7 8h10"/></svg></div><div className="device-info"><div className="device-title">Ubuntu Laptop <span className={`status-tag ${status}`}>{status === "online" ? "● ONLINE" : status === "connecting" ? "◌ CONNECTING" : "○ OFFLINE"}</span></div><p>Primary device <span>·</span> {DEVICE_ID} <span>·</span> ~/Downloads</p></div><div className="connection"><span className={`pulse ${status}`} />{status === "online" ? "Agent connected" : status === "connecting" ? "Connecting" : "Disconnected"}</div><button className="icon-button" onClick={refresh} aria-label="Refresh workspace" title="Refresh">↻</button></section>

          {notice && <div className={`notice ${notice.kind}`} role="status"><span>{notice.kind === "success" ? "✓" : notice.kind === "error" ? "!" : "i"}</span>{notice.text}<button onClick={() => setNotice(null)} aria-label="Dismiss">×</button></div>}

          <nav className="mobile-tabs" aria-label="Workspace sections">
            <button className={activeTab === "projects" ? "selected" : ""} onClick={() => setActiveTab("projects")}>Projects</button>
            <button className={activeTab === "git" ? "selected" : ""} onClick={() => { setActiveTab("git"); refreshGit(); }}>Git</button>
            <button className={activeTab === "console" ? "selected" : ""} onClick={() => setActiveTab("console")}>Console</button>
            <button className={activeTab === "processes" ? "selected" : ""} onClick={() => setActiveTab("processes")}>Processes ({runningCount})</button>
            <button className={activeTab === "folders" ? "selected" : ""} onClick={() => setActiveTab("folders")}>Downloads</button>
          </nav>

          {activeTab === "projects" && <section className="section-block">
            <div className="section-heading"><div><div className="eyebrow">PROJECT DISCOVERY</div><h2>Projects in Downloads</h2><p>Folders containing a valid package.json are detected automatically.</p></div><button className="outline-button" onClick={() => send({ type: "list_projects", request_id: createRequestId() })}>↻ Refresh projects</button></div>
            {projects.length === 0 ? <div className="empty-panel"><div className="empty-icon">⌘</div><strong>No Node.js projects detected</strong><p>Place a project folder containing package.json directly inside ~/Downloads.</p></div> : <div className="project-grid">{projects.map((project) => <article className="project-card" key={project.name}>
              <div className="project-top"><div className="project-icon">⌘</div><span className="framework-tag">{project.framework}</span></div>
              <h3>{project.name}</h3><p className="package-name">{project.package_name} · {project.package_manager}</p>
              <div className="project-path">~/Downloads/{project.name}</div>
              <div className="project-tools"><button className="outline-button small" onClick={() => selectProjectAndTab(project.name, "git")}>⑂ Git Manager</button><button className="outline-button small" onClick={() => selectProjectAndTab(project.name, "console")}>⌁ Command Console</button></div>
              <div className={`dependency-state ${project.dependencies_installed ? "installed" : "missing"}`}>{project.dependencies_installed ? "✓ node_modules detected" : "! node_modules not detected; some scripts may require dependency installation first"}</div>
              <div className="script-heading"><span>PACKAGE SCRIPTS</span><b>{project.scripts.length}</b></div>
              {project.scripts.length === 0 ? <p className="no-scripts">No scripts defined in package.json.</p> : <div className="script-list">{project.scripts.map((script) => <div className="script-row" key={script.name}><div className="script-copy"><strong>{script.name}</strong><small>{script.command}</small></div><button className="run-button" disabled={status !== "online"} onClick={() => runScript(project, script)} title={`Run ${scriptCommand(project, script.name)}`}>Run <span>▶</span></button></div>)}</div>}
            </article>)}</div>}
          </section>}

          {activeTab === "processes" && <section className="section-block">
            <div className="section-heading"><div><div className="eyebrow">PROCESS SUPERVISOR</div><h2>Running processes</h2><p>Monitor output and control commands started by NexBridge.</p></div><button className="outline-button" onClick={() => send({ type: "list_processes", request_id: createRequestId() })}>↻ Refresh</button></div>
            {sortedProcesses.length === 0 ? <div className="empty-panel"><div className="empty-icon">▣</div><strong>No managed processes</strong><p>Open Projects and press Run on a package script to start a process.</p></div> : <div className="process-list">{sortedProcesses.map((item) => <article className="process-card" key={item.process_id}>
              <div className="process-head"><div><div className="process-title">{item.project} <span className={`process-status ${item.status}`}>{statusText(item.status)}</span></div><p>{item.command} <span>· PID {item.pid}</span></p></div><div className="process-actions">{item.status === "running" && <><button className="outline-button small" onClick={() => restartProcess(item)}>Restart</button><button className="stop-button" onClick={() => stopProcess(item)}>Stop</button></>}{item.status !== "running" && item.status !== "stopping" && <button className="outline-button small" onClick={() => { if (item.kind === "shell" || item.kind === "terminal") { restartProcess(item); return; } const project = projects.find((p) => p.name === item.project); const script = project?.scripts.find((s) => s.name === item.script); if (project && script) runScript(project, script); else send({ type: "run_script", request_id: createRequestId(), project: item.project, script: item.script }); }}>Run again</button>}</div></div>
              <div className="process-meta"><span>Working directory: {item.cwd}</span><span>Started: {new Date(item.started_at).toLocaleTimeString()}</span>{(item.status === "running" || item.status === "stopping") && <span>Running for: {formatElapsed(item.started_at, clockNow)}</span>}{item.exit_code !== null && <span>Exit code: {item.exit_code}</span>}</div>
              <details className="terminal-output" open={item.status === "running"}><summary>Live output <span>{(logs[item.process_id] ?? []).length} lines available</span></summary><pre>{(logs[item.process_id] ?? []).join("\n") || "Waiting for process output…"}</pre></details>
            </article>)}</div>}
          </section>}

          {activeTab === "git" && <section className="section-block">
            <div className="section-heading"><div><div className="eyebrow">LOCAL REPOSITORY CONTROL</div><h2>Git Manager</h2><p>Inspect and synchronize a local repository connected to GitHub or another Git remote.</p></div><button className="outline-button" onClick={refreshGit}>↻ Refresh status</button></div>
            <section className="panel git-panel">
              <div className="field-row"><label htmlFor="git-project">Project</label><select id="git-project" value={selectedProject} onChange={(event) => { setSelectedProject(event.target.value); requestGitStatus(event.target.value); }}>{projects.map((project) => <option value={project.name} key={project.name}>{project.name}</option>)}</select></div>
              {!selectedProject ? <div className="empty-state">No project selected.</div> : !gitStatus ? <div className="empty-state">Loading repository status…</div> : gitStatus.error ? <div className="empty-panel"><strong>Unable to read Git status</strong><p>{gitStatus.message ?? "Agent gagal membaca status repository Git."}</p><button className="outline-button small" onClick={refreshGit}>↻ Try again</button></div> : !gitStatus.is_git ? <div className="empty-panel"><strong>Git repository not found</strong><p>{gitStatus.message ?? "Initialize or clone a repository locally before using Git Manager."}</p></div> : <>
                <div className="git-summary"><div><span>BRANCH</span><strong>{gitStatus.branch}</strong><small>{gitStatus.upstream ? `Tracking ${gitStatus.upstream}` : "No upstream configured"}</small></div><div><span>SYNC</span><strong>{gitStatus.ahead ?? 0} ↑ &nbsp; {gitStatus.behind ?? 0} ↓</strong><small>Ahead / behind upstream</small></div><div><span>CHANGES</span><strong>{(gitStatus.staged?.length ?? 0) + (gitStatus.modified?.length ?? 0) + (gitStatus.untracked?.length ?? 0)}</strong><small>Staged, modified & untracked</small></div></div>
                <div className="git-actions"><button className="outline-button small" onClick={() => runGitAction("fetch")}>Fetch</button><button className="outline-button small" onClick={() => runGitAction("pull")}>Pull</button><button className="outline-button small" onClick={() => runGitAction("push")}>Push</button><button className="outline-button small" onClick={() => runGitAction("stage_all")}>Stage all</button></div>
                <div className="git-commit-row"><input value={commitMessage} onChange={(event) => setCommitMessage(event.target.value)} placeholder="Commit message…" maxLength={160}/><button className="primary-button" onClick={() => runGitAction("commit")}>Commit</button></div>
                <div className="git-branch-row"><input value={branchName} onChange={(event) => setBranchName(event.target.value)} placeholder="Branch name for checkout / pull / push"/><button className="outline-button small" onClick={() => runGitAction("checkout")}>Switch branch</button></div>
                <div className="git-columns"><div><h3>Remotes</h3>{(gitStatus.remotes ?? []).length ? gitStatus.remotes?.map((remote) => <div className="git-list-row" key={`${remote.name}-${remote.kind}`}><strong>{remote.name}</strong><span>{remote.url}</span></div>) : <p className="muted-copy">No remote configured. Add one locally before pushing.</p>}</div><div><h3>Working tree</h3><div className="git-file-list">{(gitStatus.staged ?? []).map((name) => <div key={`s-${name}`}><b className="file-staged">S</b>{name}</div>)}{(gitStatus.modified ?? []).map((name) => <div key={`m-${name}`}><b className="file-modified">M</b>{name}</div>)}{(gitStatus.untracked ?? []).map((name) => <div key={`u-${name}`}><b className="file-untracked">?</b>{name}</div>)}{!(gitStatus.staged?.length || gitStatus.modified?.length || gitStatus.untracked?.length) && <p className="muted-copy">Working tree clean.</p>}</div></div></div>
                <div className="git-history"><h3>Recent commits</h3><pre>{(gitStatus.recent_commits ?? []).join("\n") || "No commits yet."}</pre></div>
              </>}
              {gitOutput && <div className="command-result"><div className="panel-head"><h3>Last Git operation</h3><button className="text-button" onClick={() => setGitOutput("")}>Clear</button></div><pre>{gitOutput}</pre></div>}
            </section>
          </section>}

          {activeTab === "console" && <section className="section-block">
            <div className="section-heading"><div><div className="eyebrow">LOCAL BASH SCRIPT EXECUTION</div><h2>Command Console</h2><p>Paste a complete command block, including multiple lines, chaining, pipes, redirects, and shell syntax.</p></div><span className="path-chip">Bash · multi-command</span></div>
            <section className="panel console-panel">
              <div className="field-row"><label htmlFor="console-project">Working directory</label><select id="console-project" value={selectedProject} onChange={(event) => setSelectedProject(event.target.value)}>{projects.map((project) => <option value={project.name} key={project.name}>{`~/Downloads/${project.name}`}</option>)}</select></div>
              <form onSubmit={runShellScript}>
                <label htmlFor="terminal-command">Paste commands / Bash script</label>
                <div className="command-input-row"><span className="terminal-prompt">$</span><textarea id="terminal-command" value={terminalCommand} onChange={(event) => setTerminalCommand(event.target.value)} onKeyDown={handleConsoleKeyDown} placeholder={'cd ~/Downloads/birthday-card && git pull\nnpm install\nnpm run dev'} rows={10} maxLength={16000} autoCapitalize="off" autoCorrect="off" spellCheck={false}/></div>
                <div className="console-meta"><span>{terminalCommand.length.toLocaleString()} / 16.000 karakter · {terminalCommand.split(/\r?\n/).length} baris · Ctrl/⌘ + Enter untuk menjalankan</span><button className="primary-button" type="submit" disabled={status !== "online" || !selectedProject || !terminalCommand.trim()}>Run Bash script →</button></div>
              </form>
              <div className="command-examples"><span>Insert example</span><button type="button" onClick={() => setTerminalCommand("git status\ngit pull --ff-only")}>Git update</button><button type="button" onClick={() => setTerminalCommand("npm install\nnpm run build\nnpm run lint")}>Install + QA</button><button type="button" onClick={() => setTerminalCommand("npm run dev")}>Dev server</button><button type="button" onClick={() => setTerminalCommand("git pull --ff-only && npm install && npm run dev")}>Chain commands</button><button type="button" onClick={() => setTerminalCommand("pwd && ls -la && git status")}>Inspect project</button></div>
              <div className="console-warning"><strong>Full Bash access:</strong> Script berjalan dengan hak akses akun Ubuntu yang sama seperti terminal laptop. `&&`, `||`, `;`, pipe, redirect, heredoc, variable, loop, dan perintah shell lainnya didukung. Semua script memerlukan konfirmasi. Direktori kerja awal adalah proyek terpilih, tetapi Bash bukan sandbox dan script dapat mengakses file lain sesuai permission akun. Gunakan hanya perintah/proyek yang kamu percaya. Terminal interaktif yang menunggu input (misalnya prompt password atau TUI) belum didukung pada rilis ini.</div>
              <div className="command-result"><div className="panel-head"><h3>Latest Bash output</h3>{latestTerminalProcess && <span className={`process-status ${latestTerminalProcess.status}`}>{statusText(latestTerminalProcess.status)}</span>}</div>{latestTerminalProcess ? <><div className="process-meta"><span>PID {latestTerminalProcess.pid}</span><span>{latestTerminalProcess.command}</span><span>{latestTerminalProcess.cwd}</span></div><pre>{(logs[latestTerminalProcess.process_id] ?? []).join("\n") || "Waiting for output…"}</pre>{(latestTerminalProcess.status === "running" || latestTerminalProcess.status === "stopping") && <button className="stop-button" onClick={() => stopProcess(latestTerminalProcess)}>Stop process</button>}{latestTerminalProcess.status !== "running" && latestTerminalProcess.status !== "stopping" && <button className="outline-button small" onClick={() => restartProcess(latestTerminalProcess)}>Run again</button>}</> : <pre>No command has been executed for this project in this session.</pre>}</div>
            </section>
          </section>}

          {activeTab === "folders" && <section className="section-block">
            <div className="section-heading"><div><div className="eyebrow">LOCAL FILESPACE</div><h2>Downloads directory</h2><p>View folders and create a new project directory.</p></div><div className="path-chip">⌂ &nbsp;~/Downloads</div></div>
            <div className="folder-layout"><section className="panel"><div className="panel-head"><div><h3>Your folders</h3><p>{folders.length} {folders.length === 1 ? "folder" : "folders"} found</p></div><button className="text-button" onClick={() => send({ type: "list_folders", request_id: createRequestId() })}>↻ Refresh</button></div>
              {folders.length === 0 ? <div className="empty-state"><div className="empty-icon">▱</div><strong>No folders found</strong></div> : <div className="folder-list">{folders.map((folder) => <div className="folder-row" key={folder.name}><div className="folder-icon">▰</div><div className="folder-name">{folder.name}<small>~/Downloads/{folder.name}</small></div></div>)}</div>}
              {lastUpdated && <div className="updated">Last synced at {lastUpdated}</div>}
            </section>
            <section className="panel create-panel"><div className="create-icon">＋</div><div className="eyebrow">QUICK ACTION</div><h3>Create a folder</h3><p>Create a directory directly inside your approved local workspace.</p><form onSubmit={createFolder}><label htmlFor="folder-name">Folder name</label><div className="input-wrap"><input id="folder-name" value={folderName} onChange={(event) => setFolderName(event.target.value)} placeholder="e.g. my-new-project" maxLength={64} autoComplete="off"/><span className="input-count">{folderName.length}/64</span></div><button className="primary-button" type="submit" disabled={busy || status !== "online"}>{busy ? "Creating…" : "Create folder →"}</button></form><div className="permission-note">⌑ Restricted to ~/Downloads</div></section></div>
          </section>}

          <footer><span>© 2026 NexBridge v0.3.4</span><span><i /> Your machine. Your projects. Your control.</span></footer>
        </div>
      </section>
    </main>
  );
}
