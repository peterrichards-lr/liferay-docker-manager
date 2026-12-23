from ldm_core.handlers.base import BaseHandler


class DiagnosticsService(BaseHandler):
    """Service for diagnostic and maintenance commands."""

    def __init__(self, manager=None):
        self.manager = manager

    def cmd_info(
        self,
        project_id=None,
        credentials_only=False,
        credential_type="admin",
        password_only=False,
        as_json=False,
        include_meta=False,
    ):
        """Displays project metadata information."""
        from ldm_core.diagnostics.info import run_info

        run_info(
            self,
            project_id,
            credentials_only,
            credential_type,
            password_only,
            as_json=as_json,
            include_meta=include_meta,
        )

    def cmd_status(
        self, project_id=None, all_projects=False, detailed=False, as_json=False
    ):
        from ldm_core.diagnostics.info import run_status

        run_status(self, project_id, all_projects, detailed, as_json=as_json)

    def cmd_update_check(self, force=True):
        from ldm_core.diagnostics.upgrade import run_update_check

        run_update_check(self, force)

    def cmd_clear_cache(self):
        from ldm_core.diagnostics.prune import run_clear_cache

        run_clear_cache(self)

    def cmd_cache(self, target="all"):
        from ldm_core.diagnostics.prune import run_cache

        run_cache(self, target)

    def cmd_upgrade(self):
        from ldm_core.diagnostics.upgrade import run_upgrade

        run_upgrade(self)

    def cmd_doctor(self, project_id=None, all_projects=False, fix_hosts=False):
        from ldm_core.diagnostics.doctor import run_doctor

        run_doctor(self, project_id, all_projects, fix_hosts)

    def cmd_list(self, as_json=False):
        from ldm_core.diagnostics.info import run_list

        run_list(self, as_json=as_json)

    def cmd_prune(self):
        from ldm_core.diagnostics.prune import run_prune

        run_prune(self)

    def cmd_completion(self, target_shell=None):
        from ldm_core.diagnostics.completions import run_completion

        run_completion(self, target_shell)

    def cmd_man(self):
        from ldm_core.diagnostics.completions import run_man

        run_man(self)

    def cmd_setup_completion(self, target_shell=None):
        from ldm_core.diagnostics.completions import run_setup_completion

        run_setup_completion(self, target_shell)

    def validate_lcp_json(self, file_path):
        from ldm_core.diagnostics.doctor import validate_lcp_json

        return validate_lcp_json(self, file_path)
