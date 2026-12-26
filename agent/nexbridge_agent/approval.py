from __future__ import annotations

import asyncio
import os
import secrets
import unicodedata
from pathlib import Path


class LocalApprovalGate:
    """Require a fresh, out-of-band confirmation at the Agent host's TTY."""

    async def approve(
        self,
        *,
        project: str,
        operation: str,
        command: str,
        operator: str | None = None,
    ) -> bool:
        return await asyncio.to_thread(
            self._approve_sync,
            project=project,
            operation=operation,
            command=command,
            operator=operator,
        )

    @staticmethod
    def _approve_sync(
        *,
        project: str,
        operation: str,
        command: str,
        operator: str | None = None,
    ) -> bool:
        tty_path = Path("/dev/tty")
        stage = "opening /dev/tty"
        try:
            with tty_path.open("r+", encoding="utf-8", buffering=1) as tty:
                stage = "verifying controlling terminal"
                try:
                    foreground_group = os.tcgetpgrp(tty.fileno())
                except OSError as exc:
                    raise RuntimeError(
                        "Persetujuan lokal tidak tersedia: controlling terminal "
                        f"tidak dapat diverifikasi (errno={exc.errno}: {exc.strerror})."
                    ) from exc
                if foreground_group != os.getpgrp():
                    raise RuntimeError(
                        "Persetujuan lokal tidak tersedia: Agent berjalan di background. "
                        "Jalankan Agent dari terminal foreground agar input tidak dihentikan oleh SIGTTIN."
                    )
                challenge = secrets.token_hex(3).upper()
                stage = "writing approval heading"
                tty.write("\n[NexBridge] PERSETUJUAN LOKAL DIPERLUKAN\n")
                stage = "writing project details"
                tty.write(f"Proyek   : {project}\n")
                stage = "writing operation details"
                tty.write(f"Operasi  : {operation}\n")
                stage = "writing requester details"
                tty.write(f"Peminta  : {operator or 'identitas remote tidak terverifikasi'}\n")
                stage = "writing command heading"
                tty.write("Perintah yang akan dijalankan (control characters escaped):\n")
                for line in command.splitlines() or [""]:
                    safe_line = "".join(
                        f"\\u{ord(char):04x}" if unicodedata.category(char) in {"Cc", "Cf", "Cs"} else char
                        for char in line
                    )
                    stage = "writing command"
                    tty.write(f"  | {safe_line}\n")
                stage = "writing approval challenge"
                tty.write(f"Untuk menyetujui, ketik tepat: APPROVE {challenge}\n")
                stage = "writing input prompt"
                tty.write("Input: ")
                stage = "reading approval response"
                response = tty.readline(128).strip()
                approved = secrets.compare_digest(response, f"APPROVE {challenge}")
                stage = "writing approval result"
                tty.write("Persetujuan diterima.\n" if approved else "Persetujuan ditolak.\n")
                return approved
        except OSError as exc:
            error_number = exc.errno if exc.errno is not None else "unknown"
            error_detail = exc.strerror or str(exc)
            raise RuntimeError(
                "Persetujuan lokal tidak tersedia: terminal interaktif (/dev/tty) "
                f"gagal pada tahap '{stage}' "
                f"(errno={error_number}: {error_detail}). Operasi ditolak."
            ) from exc


class OwnerBrokerApprovalGate(LocalApprovalGate):
    """Run owner approval on the Broker's controlling-terminal thread."""

    async def approve(
        self,
        *,
        project: str,
        operation: str,
        command: str,
        operator: str | None = None,
    ) -> bool:
        # The Broker owns the interactive terminal. Do not move /dev/tty
        # interaction into the asyncio worker pool: keep terminal I/O on the
        # thread that started the Broker and verified its controlling TTY.
        return self._approve_sync(
            project=project,
            operation=operation,
            command=command,
            operator=operator,
        )
