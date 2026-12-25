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
        try:
            with tty_path.open("r+", encoding="utf-8", buffering=1) as tty:
                try:
                    foreground_group = os.tcgetpgrp(tty.fileno())
                except OSError as exc:
                    raise RuntimeError(
                        "Persetujuan lokal tidak tersedia: controlling terminal tidak dapat diverifikasi."
                    ) from exc
                if foreground_group != os.getpgrp():
                    raise RuntimeError(
                        "Persetujuan lokal tidak tersedia: Agent berjalan di background. "
                        "Jalankan Agent dari terminal foreground agar input tidak dihentikan oleh SIGTTIN."
                    )
                challenge = secrets.token_hex(3).upper()
                tty.write("\n[NexBridge] PERSETUJUAN LOKAL DIPERLUKAN\n")
                tty.write(f"Proyek   : {project}\n")
                tty.write(f"Operasi  : {operation}\n")
                tty.write(f"Peminta  : {operator or 'identitas remote tidak terverifikasi'}\n")
                tty.write("Perintah yang akan dijalankan (control characters escaped):\n")
                for line in command.splitlines() or [""]:
                    safe_line = "".join(
                        f"\\u{ord(char):04x}" if unicodedata.category(char) in {"Cc", "Cf", "Cs"} else char
                        for char in line
                    )
                    tty.write(f"  | {safe_line}\n")
                tty.write(f"Untuk menyetujui, ketik tepat: APPROVE {challenge}\n")
                tty.write("Input: ")
                response = tty.readline(128).strip()
                tty.write("Persetujuan diterima.\n" if secrets.compare_digest(response, f"APPROVE {challenge}") else "Persetujuan ditolak.\n")
                return secrets.compare_digest(response, f"APPROVE {challenge}")
        except OSError as exc:
            raise RuntimeError(
                "Persetujuan lokal tidak tersedia: Agent harus dijalankan dari terminal interaktif (/dev/tty). Operasi ditolak."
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
        # interaction into asyncio's worker pool: keep terminal I/O on the
        # thread that started the Broker and verified its controlling TTY.
        return self._approve_sync(
            project=project,
            operation=operation,
            command=command,
            operator=operator,
        )

