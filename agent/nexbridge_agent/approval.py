from __future__ import annotations

import asyncio
import os
import secrets
import unicodedata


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
        stage = "opening /dev/tty"
        tty_fd: int | None = None
        try:
            tty_fd = os.open("/dev/tty", os.O_RDWR | getattr(os, "O_CLOEXEC", 0))
            stage = "verifying controlling terminal"
            try:
                foreground_group = os.tcgetpgrp(tty_fd)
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

            def write_text(value: str) -> None:
                remaining = memoryview(value.encode("utf-8"))
                while remaining:
                    written = os.write(tty_fd, remaining)
                    if written <= 0:
                        raise OSError(5, "terminal write returned no data")
                    remaining = remaining[written:]

            challenge = secrets.token_hex(3).upper()
            stage = "writing approval heading"
            write_text("\n[NexBridge] PERSETUJUAN LOKAL DIPERLUKAN\n")
            stage = "writing project details"
            write_text(f"Proyek   : {project}\n")
            stage = "writing operation details"
            write_text(f"Operasi  : {operation}\n")
            stage = "writing requester details"
            write_text(f"Peminta  : {operator or 'identitas remote tidak terverifikasi'}\n")
            stage = "writing command heading"
            write_text("Perintah yang akan dijalankan (control characters escaped):\n")
            for line in command.splitlines() or [""]:
                safe_line = "".join(
                    f"\\u{ord(char):04x}" if unicodedata.category(char) in {"Cc", "Cf", "Cs"} else char
                    for char in line
                )
                stage = "writing command"
                write_text(f"  | {safe_line}\n")
            stage = "writing approval challenge"
            write_text(f"Untuk menyetujui, ketik tepat: APPROVE {challenge}\n")
            stage = "writing input prompt"
            write_text("Input: ")
            stage = "reading approval response"
            response = os.read(tty_fd, 128).decode("utf-8", errors="replace").strip()
            approved = secrets.compare_digest(response, f"APPROVE {challenge}")
            stage = "writing approval result"
            write_text("Persetujuan diterima.\n" if approved else "Persetujuan ditolak.\n")
            return approved
        except OSError as exc:
            error_number = exc.errno if exc.errno is not None else "unknown"
            error_detail = exc.strerror or str(exc)
            raise RuntimeError(
                "Persetujuan lokal tidak tersedia: terminal interaktif (/dev/tty) "
                f"gagal pada tahap '{stage}' "
                f"(errno={error_number}: {error_detail}). Operasi ditolak."
            ) from exc
        finally:
            if tty_fd is not None:
                try:
                    os.close(tty_fd)
                except OSError:
                    pass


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
        # interaction into the asyncio worker pool: keep terminal I/O on
        # the thread that started the Broker and verified its controlling TTY.
        return self._approve_sync(
            project=project,
            operation=operation,
            command=command,
            operator=operator,
        )
