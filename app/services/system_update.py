"""Safe Git-based application updates initiated from the admin panel."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path, PurePosixPath
from typing import Any

from app.core.config import settings


REMOTE_MAIN = "refs/remotes/origin/main"
VERIFIED_MAIN = "refs/simplitv/verified-main"
ROLLBACK_BACKUP = "refs/simplitv/pre-rollback"


class SystemUpdateError(RuntimeError):
    """An update cannot be completed safely."""

    def __init__(self, message: str, http_status: int = 409):
        super().__init__(message)
        self.http_status = http_status


class SystemUpdateManager:
    """Compare the checked-out ``main`` branch with ``origin/main`` and update it."""

    def __init__(self, project_dir: Path | None = None) -> None:
        self.project_dir = (project_dir or settings.BASE_DIR).resolve()
        self._lock = threading.RLock()
        self._restart_scheduled = False

    def _git(self, *args: str, timeout: int = 30) -> str:
        env = os.environ.copy()
        env["GIT_TERMINAL_PROMPT"] = "0"

        try:
            result = subprocess.run(
                ["git", *args],
                cwd=self.project_dir,
                env=env,
                capture_output=True,
                text=True,
                errors="surrogateescape",
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise SystemUpdateError(
                "Git no está instalado en el servidor.", http_status=503
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise SystemUpdateError(
                "La operación con Git excedió el tiempo de espera.", http_status=504
            ) from exc

        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            if detail:
                detail = detail.splitlines()[-1]
            else:
                detail = "Git terminó con un error desconocido."
            raise SystemUpdateError(detail, http_status=503)

        return result.stdout if "-z" in args else result.stdout.strip()

    def _status_without_lock(self, *, fetch: bool) -> dict[str, Any]:
        inside_repo = self._git("rev-parse", "--is-inside-work-tree")
        if inside_repo != "true":
            raise SystemUpdateError(
                "La aplicación no se está ejecutando desde un repositorio Git.",
                http_status=503,
            )

        branch = self._git("branch", "--show-current")
        if branch != "main":
            raise SystemUpdateError(
                f"La rama activa es '{branch or 'HEAD separado'}'; se requiere 'main'.",
                http_status=409,
            )

        if fetch:
            self._git("fetch", "--quiet", "origin", f"+refs/heads/main:{REMOTE_MAIN}", timeout=45)

        local_commit = self._git("rev-parse", "HEAD")
        remote_commit = self._git("rev-parse", REMOTE_MAIN)
        counts = self._git(
            "rev-list", "--left-right", "--count", f"{local_commit}...{remote_commit}"
        ).split()
        if len(counts) != 2:
            raise SystemUpdateError(
                "Git devolvió un estado de sincronización inesperado.", http_status=503
            )

        ahead_by, behind_by = (int(value) for value in counts)
        tracked_changes = bool(
            self._git("status", "--porcelain", "--untracked-files=no")
        )
        verified_commit = self._git("for-each-ref", "--format=%(objectname)", VERIFIED_MAIN)
        if fetch and local_commit == remote_commit and verified_commit != local_commit:
            self._git("update-ref", VERIFIED_MAIN, local_commit)

        rollback = ahead_by > 0 and behind_by == 0 and local_commit == verified_commit
        update_available = behind_by > 0 or rollback
        diverged = ahead_by > 0 and behind_by > 0
        can_update = update_available and not diverged and not tracked_changes

        if diverged:
            state = "diverged"
            message = (
                "La rama local y origin/main han divergido. Resuelve el historial "
                "manualmente antes de actualizar."
            )
        elif tracked_changes and update_available:
            state = "local_changes"
            message = (
                "Hay una actualización, pero existen cambios locales rastreados. "
                "Guárdalos o revísalos antes de actualizar."
            )
        elif rollback:
            state = "rollback_available"
            message = f"origin/main retrocedió de {local_commit[:12]} a {remote_commit[:12]}."
        elif update_available:
            state = "update_available"
            message = f"Hay {behind_by} commit(s) nuevo(s) en origin/main."
        elif ahead_by > 0:
            state = "local_ahead"
            message = f"La copia local está {ahead_by} commit(s) por delante de origin/main."
        elif tracked_changes:
            state = "local_changes"
            message = "El código está al día, pero contiene cambios locales rastreados."
        else:
            state = "up_to_date"
            message = "El sistema está actualizado."

        return {
            "supported": True,
            "state": state,
            "message": message,
            "branch": branch,
            "update_available": update_available,
            "can_update": can_update,
            "dirty": tracked_changes,
            "diverged": diverged,
            "rollback": rollback,
            "ahead_by": ahead_by,
            "behind_by": behind_by,
            "local_commit": local_commit,
            "remote_commit": remote_commit,
            "restart_scheduled": self._restart_scheduled,
        }

    def get_status(self, *, fetch: bool = True) -> dict[str, Any]:
        """Return update state after optionally refreshing ``origin/main``."""
        with self._lock:
            return self._status_without_lock(fetch=fetch)

    def _apply_rollback(self, previous: str, target: str) -> None:
        for operation in (
            "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge",
            "rebase-apply", "sequencer", "BISECT_START",
        ):
            git_path = Path(self._git("rev-parse", "--git-path", operation))
            if (self.project_dir / git_path).exists():
                raise SystemUpdateError("Hay una operación de Git en curso.")

        compatibility_changes = self._git(
            "diff", "--name-only", previous, target, "--",
            "requirements.txt", "app/db", "app/models", "scripts/patch_migrate.py",
            "scripts/migrate_v2.py",
        )
        if compatibility_changes:
            raise SystemUpdateError(
                "El retroceso cambia dependencias o archivos de base de datos. Requiere revisión manual."
            )

        index_entries = self._git("ls-files", "-v", "-z").split("\0")
        if any(entry and (entry[0] == "S" or entry[0].islower()) for entry in index_entries):
            raise SystemUpdateError("El índice de Git oculta cambios de algunos archivos rastreados.")

        # Git's two-tree check may allow overwriting ignored paths. Check those
        # explicitly as well, including file-to-directory changes.
        target_files = {
            PurePosixPath(name.casefold())
            for name in self._git("ls-tree", "-r", "--name-only", "-z", target).split("\0")
            if name
        }
        target_dirs = {parent for name in target_files for parent in name.parents}
        ignored_paths = self._git(
            "ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z"
        ).split("\0")
        for name in filter(None, ignored_paths):
            path = PurePosixPath(name.casefold())
            if path in target_files or path in target_dirs or target_files.intersection(path.parents):
                raise SystemUpdateError("Git bloqueó el retroceso para proteger archivos locales ignorados.")

        try:
            self._git("read-tree", "-n", "-m", "-u", previous, target)
        except SystemUpdateError as exc:
            raise SystemUpdateError(f"Git bloqueó el retroceso para proteger archivos locales. {exc}") from exc

        self._git("update-ref", ROLLBACK_BACKUP, previous)
        self._git("reset", "--hard", target, timeout=120)

    def apply_update(
        self, *, rollback_from: str | None = None, rollback_to: str | None = None
    ) -> dict[str, Any]:
        """Apply the available fast-forward or the explicitly confirmed rollback."""
        with self._lock:
            if self._restart_scheduled:
                raise SystemUpdateError("El reinicio del sistema ya está programado.")

            current = self._status_without_lock(fetch=True)
            if current["rollback"] or rollback_from is not None or rollback_to is not None:
                if not current["rollback"] or (rollback_from, rollback_to) != (
                    current["local_commit"], current["remote_commit"]
                ):
                    raise SystemUpdateError(
                        "El retroceso requiere confirmar las revisiones actuales. Vuelve a comprobar el estado."
                    )
            if not current["update_available"]:
                raise SystemUpdateError("El sistema ya está actualizado.")
            if current["diverged"]:
                raise SystemUpdateError(
                    "La rama local ha divergido de origin/main; no se hará un merge automático."
                )
            if current["dirty"]:
                raise SystemUpdateError(
                    "Hay cambios locales rastreados. Se canceló la actualización para protegerlos."
                )

            previous_commit = current["local_commit"]
            if current["rollback"]:
                self._apply_rollback(previous_commit, current["remote_commit"])
            else:
                self._git("pull", "--ff-only", "origin", "main", timeout=120)
            updated = self._status_without_lock(fetch=False)
            if (
                updated["local_commit"] == previous_commit
                or updated["local_commit"] != updated["remote_commit"]
                or (current["rollback"] and updated["local_commit"] != current["remote_commit"])
            ):
                raise SystemUpdateError(
                    "Git no dejó la copia local sincronizada con origin/main.",
                    http_status=500,
                )

            self._git("update-ref", VERIFIED_MAIN, updated["local_commit"])
            return {
                "message": (
                    "Retroceso aplicado. SimpliTV se reiniciará ahora."
                    if current["rollback"]
                    else "Actualización aplicada. SimpliTV se reiniciará ahora."
                ),
                "previous_commit": previous_commit,
                "current_commit": updated["local_commit"],
                "restart_pending": True,
            }

    def schedule_restart(self, delay_seconds: float = 1.5) -> None:
        """Replace this Python process after the HTTP response has been delivered."""
        with self._lock:
            if self._restart_scheduled:
                return
            self._restart_scheduled = True

        timer = threading.Timer(delay_seconds, self._restart_process)
        timer.daemon = True
        timer.start()

    def _restart_process(self) -> None:
        """Re-execute the exact Python entrypoint used to start the server."""
        executable = sys.executable
        argv = [executable, *sys.argv]
        os.chdir(self.project_dir)
        os.execv(executable, argv)


system_update_manager = SystemUpdateManager()
