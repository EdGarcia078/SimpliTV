"""Safe Git-based application updates initiated from the admin panel."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path, PurePosixPath
from typing import Any

from app.services.languages import Message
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
                Message("system_update.git_is_not_installed_on_the_server"), http_status=503
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise SystemUpdateError(
                Message("system_update.the_git_operation_timed_out"), http_status=504
            ) from exc

        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            if detail:
                detail = detail.splitlines()[-1]
            else:
                detail = Message("system_update.git_exited_with_an_unknown_error")
            raise SystemUpdateError(detail, http_status=503)

        return result.stdout if "-z" in args else result.stdout.strip()

    def _status_without_lock(self, *, fetch: bool) -> dict[str, Any]:
        inside_repo = self._git("rev-parse", "--is-inside-work-tree")
        if inside_repo != "true":
            raise SystemUpdateError(
                Message("system_update.the_application_is_not_running_from_a"),
                http_status=503,
            )

        branch = self._git("branch", "--show-current")
        if branch != "main":
            raise SystemUpdateError(
                Message("system_update.the_active_branch_is_value1_switch_to", value1=branch or 'HEAD separado'),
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
                Message("system_update.git_returned_an_unexpected_sync_status"), http_status=503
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
                Message("system_update.the_local_branch_and_origin_main_have")
            )
        elif tracked_changes and update_available:
            state = "local_changes"
            message = (
                Message("system_update.an_update_is_available_save_or_review")
            )
        elif rollback:
            state = "rollback_available"
            message = Message("system_update.origin_main_moved_from_value1_back_to", value1=local_commit[:12], value2=remote_commit[:12])
        elif update_available:
            state = "update_available"
            message = Message("system_update.new_commits_on_origin_main_behind_by", behind_by=behind_by)
        elif ahead_by > 0:
            state = "local_ahead"
            message = Message("system_update.commits_ahead_of_origin_main_ahead_by", ahead_by=ahead_by)
        elif tracked_changes:
            state = "local_changes"
            message = Message("system_update.the_checkout_is_up_to_date_and")
        else:
            state = "up_to_date"
            message = Message("system_update.the_system_is_up_to_date")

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
                raise SystemUpdateError(Message("system_update.a_git_operation_is_already_running"))

        compatibility_changes = self._git(
            "diff", "--name-only", previous, target, "--",
            "requirements.txt", "app/db", "app/models", "scripts/patch_migrate.py",
            "scripts/migrate_v2.py",
        )
        if compatibility_changes:
            raise SystemUpdateError(
                Message("system_update.the_rollback_changes_dependencies_or_database_files")
            )

        index_entries = self._git("ls-files", "-v", "-z").split("\0")
        if any(entry and (entry[0] == "S" or entry[0].islower()) for entry in index_entries):
            raise SystemUpdateError(Message("system_update.the_git_index_is_hiding_changes_to"))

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
                raise SystemUpdateError(Message("system_update.git_blocked_the_rollback_to_protect_ignored"))

        try:
            self._git("read-tree", "-n", "-m", "-u", previous, target)
        except SystemUpdateError as exc:
            raise SystemUpdateError(Message("system_update.git_blocked_the_rollback_to_protect_local", exc=exc)) from exc

        self._git("update-ref", ROLLBACK_BACKUP, previous)
        self._git("reset", "--hard", target, timeout=120)

    def apply_update(
        self, *, rollback_from: str | None = None, rollback_to: str | None = None
    ) -> dict[str, Any]:
        """Apply the available fast-forward or the explicitly confirmed rollback."""
        with self._lock:
            if self._restart_scheduled:
                raise SystemUpdateError(Message("system_update.the_restart_is_already_scheduled"))

            current = self._status_without_lock(fetch=True)
            if current["rollback"] or rollback_from is not None or rollback_to is not None:
                if not current["rollback"] or (rollback_from, rollback_to) != (
                    current["local_commit"], current["remote_commit"]
                ):
                    raise SystemUpdateError(
                        Message("system_update.check_update_status_again_and_confirm_the")
                    )
            if not current["update_available"]:
                raise SystemUpdateError(Message("system_update.the_system_is_already_up_to_date"))
            if current["diverged"]:
                raise SystemUpdateError(
                    Message("system_update.the_local_branch_has_diverged_from_origin")
                )
            if current["dirty"]:
                raise SystemUpdateError(
                    Message("system_update.the_update_was_canceled_to_protect_local")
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
                    Message("system_update.the_local_checkout_did_not_sync_with"),
                    http_status=500,
                )

            self._git("update-ref", VERIFIED_MAIN, updated["local_commit"])
            return {
                "message": (
                    Message("system_update.rollback_applied_simplitv_will_restart_now")
                    if current["rollback"]
                    else Message("system_update.update_applied_simplitv_will_restart_now")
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
