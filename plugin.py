"""Ansible runner for the feature tree.

For each feature path a host has (ancestors included: kube → kube.cluster →
kube.cluster.oak), the feature's playbooks run against the hosts that have it,
then its roles (wrapped in a generated play). Variables come from the
inventory: feature vars merged root → leaf, then the host's own vars.

"Run a playbook" runs any playbook of the repository as it is: with the
repository's own inventory, ansible.cfg, Galaxy requirements and SOPS files,
so the same playbook runs the same from labdex and by hand.
"""
import hashlib
import inspect
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from labdex.features import chain, expanded
from labdex.plugins.base import Change, Plugin as Base, PluginError


class Plugin(Base):
    # ---------------------------------------------------------------- source
    @property
    def source_dir(self) -> Path:
        s = self.settings
        if s.get("source") == "git":
            return Path(s.get("path") or (self.ctx.data_dir / "ansible-src" / self.ctx.name))
        p = Path(s.get("path") or "")
        if not str(p):
            raise PluginError("set the playbook folder")
        return p

    def _require_source(self) -> Path:
        d = self.source_dir
        if not d.is_dir():
            hint = "run 'Pull repository' first" if self.settings.get("source") == "git" else "mount it into the container"
            raise PluginError(f"{d} doesn't exist; {hint}")
        return d

    def run_pull(self, params):
        s = self.settings
        if s.get("source") != "git":
            raise PluginError("the source is a folder; nothing to pull")
        if not s.get("repo_url"):
            raise PluginError("set the git repository")
        git = shutil.which("git")
        if git is None:
            raise PluginError("git isn't installed")
        dest = self.source_dir
        with tempfile.TemporaryDirectory(prefix="labdex-git-") as tmp:
            env = {**os.environ, "HOME": tmp, "GIT_TERMINAL_PROMPT": "0"}
            if s.get("deploy_key"):
                key = Path(tmp) / "key"
                fd = os.open(key, os.O_WRONLY | os.O_CREAT, 0o600)
                with os.fdopen(fd, "w") as f:
                    f.write(s["deploy_key"].strip() + "\n")
                kh = Path(tmp) / "known_hosts"
                if (s.get("git_known_hosts") or "").strip():
                    kh.write_text(s["git_known_hosts"].strip() + "\n")
                    strict = "yes"
                else:
                    self.log("no git server host keys set: accepting the key the server shows (set 'Git server host keys')")
                    strict = "accept-new"
                env["GIT_SSH_COMMAND"] = f"ssh -i {key} -o IdentitiesOnly=yes -o StrictHostKeyChecking={strict} -o UserKnownHostsFile={kh}"
            branch = s.get("branch") or "main"
            if (dest / ".git").is_dir():
                cmds = [[git, "-C", str(dest), "fetch", "--depth", "1", "origin", branch],
                        [git, "-C", str(dest), "reset", "--hard", "FETCH_HEAD"]]
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                cmds = [[git, "clone", "--depth", "1", "--branch", branch, s["repo_url"], str(dest)]]
            for cmd in cmds:
                self.log("$ " + " ".join(cmd[1:]))
                p = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=300)
                for line in (p.stdout + p.stderr).splitlines():
                    self.log(line)
                if p.returncode:
                    raise PluginError(f"git failed ({p.returncode})")
            head = subprocess.run([git, "-C", str(dest), "rev-parse", "--short", "HEAD"], capture_output=True, text=True, env=env)
        return {"message": f"{s['repo_url']} @ {branch} {head.stdout.strip()}"}

    def test(self):
        if shutil.which("ansible-playbook") is None:
            raise PluginError("ansible-playbook isn't installed in this labdex instance (build the image with ANSIBLE=1)")
        d = self._require_source()
        feats = self.ctx.inventory.features()
        missing = [f"{p}: {pb}" for p, f in feats.items() for pb in f["playbooks"] if not (d / pb).is_file()]
        missing += [f"{p}: role {r}" for p, f in feats.items() for r in f["roles"] if not (d / "roles" / r).is_dir()]
        if missing:
            raise PluginError("not found in the source: " + "; ".join(missing[:10]))
        return f"OK: {len(feats)} features, source {d}"

    # ------------------------------------------------------------ inventory
    def _inventory(self, hosts: list[dict]) -> dict:
        inv = self.ctx.inventory.ansible_inventory()
        keep = {h["name"] for h in hosts}
        hv = inv["all"]["hosts"]
        for name in list(hv):
            if name not in keep:
                del hv[name]
        for h in hosts:
            ms = h.get("module_settings") or {}
            if ms.get("ssh_user"):
                hv[h["name"]]["ansible_user"] = ms["ssh_user"]
            if ms.get("port"):
                hv[h["name"]]["ansible_port"] = ms["port"]
        for g in inv["all"]["children"].values():
            g["hosts"] = {n: None for n in g["hosts"] if n in keep}
        return inv

    # ---------------------------------------------------------------- steps
    def steps(self, hosts: list[dict], only: str = "") -> list[dict]:
        """[{feature, kind: playbook|roles, ref, hosts}] in run order."""
        feats = self.ctx.inventory.features()
        if only and only not in feats:
            raise PluginError(f"no feature '{only}'")
        per_host = {}
        for h in hosts:
            paths = expanded(h.get("features") or [])
            if only:
                if not any(p == only or p.startswith(only + ".") for p in paths):
                    continue
                line = set(chain(only))
                paths = [p for p in paths if p in line or p.startswith(only + ".")]
            per_host[h["name"]] = paths
        order = []
        for paths in per_host.values():
            for p in paths:
                if p not in order:
                    order.append(p)
        # first appearance keeps every ancestor before its descendants (expanded() is ancestors-first)
        out = []
        for p in order:
            f = feats.get(p)
            if f is None:
                continue  # an implied parent that isn't defined
            targets = sorted(n for n, paths in per_host.items() if p in paths)
            for pb in f["playbooks"]:
                out.append({"feature": p, "kind": "playbook", "ref": pb, "hosts": targets})
            if f["roles"]:
                out.append({"feature": p, "kind": "roles", "ref": ", ".join(f["roles"]), "roles": f["roles"], "hosts": targets})
        return out

    def _run_step(self, step, inv, src, check):
        kw = {"inventory_override": inv, "limit": ",".join(step["hosts"]), "base_dir": src,
              "roles_path": src / "roles", "check": check, "diff": True}
        if step["kind"] == "playbook":
            return self.ctx.ansible(step["ref"], **kw)
        play = [{"name": f"labdex feature {step['feature']}", "hosts": "all", "become": bool(self.settings.get("become", True)),
                 "roles": step["roles"]}]
        return self.ctx.ansible(inline=play, **kw)

    def _plan(self, hosts, only=""):
        src = self._require_source()
        steps = self.steps(hosts, only)
        if not steps:
            self.log("no host has a feature with playbooks or roles")
            return []
        inv = self._inventory(hosts)
        changes, total = [], 0
        for st in steps:
            label = f"{st['feature']}: {st['ref']}"
            if self.settings.get("plan_with_check", True):
                self.log(f"--- check {label} on {', '.join(st['hosts'])}")
                res = self._run_step(st, inv, src, check=True)
                if not res.ok:
                    raise PluginError(f"check of {label} failed (rc={res.rc}, failed={res.failed}, unreachable={res.unreachable})")
                total += res.changed
                summary = f"{res.changed} task(s) would change on {len(st['hosts'])} host(s)"
            else:
                summary = f"runs on {len(st['hosts'])} host(s) (not checked)"
                total += 1
            changes.append(Change("ansible", st["kind"], label, summary, None, {"hosts": st["hosts"]}, {"step": st}))
        if self.settings.get("plan_with_check", True) and total == 0:
            self.log("check mode reports nothing to change")
            return []
        return changes

    def _apply(self, changes, hosts):
        src = self._require_source()
        inv = self._inventory(hosts)
        changed = 0
        for c in changes:
            st = c.data["step"]
            self.log(f"--- run {c.name} on {', '.join(st['hosts'])}")
            res = self._run_step(st, inv, src, check=False)
            if not res.ok:
                raise PluginError(f"{c.name} failed (rc={res.rc}, failed={res.failed}, unreachable={res.unreachable}); later steps didn't run")
            changed += res.changed
        return {"changed": changed, "steps": len(changes)}

    def _machines(self) -> list[dict]:
        """VIPs are addresses, not machines: Ansible never targets them (their members get labdex_vips)."""
        return [h for h in self.ctx.hosts() if h.get("kind") != "vip"]

    def plan_apply_features(self, params):
        return self._plan(self._machines(), (params.get("feature") or "").strip())

    def apply_apply_features(self, changes, params):
        return self._apply(changes, self._machines())

    def _one(self, params) -> list[dict]:
        h = self.ctx.host(params["host"])
        if h is None:
            raise PluginError(f"{params['host']} isn't enabled for {self.ctx.name}")
        if h.get("kind") == "vip":
            raise PluginError(f"{h['name']} is a VIP; run this on one of its members ({', '.join(h.get('vip_members') or []) or 'none yet'})")
        return [h]

    def plan_host_features(self, params):
        return self._plan(self._one(params))

    def apply_host_features(self, changes, params):
        return self._apply(changes, self._one(params))

    # ------------------------------------------------------------- ad hoc
    def _adhoc(self, params, tasks, become):
        hosts = self._one(params)
        src = self.source_dir if self.source_dir.is_dir() else self.ctx.plugin_dir
        play = [{"name": "labdex ad-hoc", "hosts": "all", "gather_facts": False, "become": become, "tasks": tasks}]
        res = self.ctx.ansible(inline=play, inventory_override=self._inventory(hosts), limit=params["host"], base_dir=src)
        if not res.ok:
            raise PluginError(f"failed (rc={res.rc}, failed={res.failed}, unreachable={res.unreachable})")
        return {"changed": res.changed}

    def run_command(self, params):
        tasks = [{"name": "command", "ansible.builtin.shell": params["command"], "register": "out"},
                 {"name": "output", "ansible.builtin.debug": {"var": "out.stdout_lines"}}]
        return self._adhoc(params, tasks, bool(params.get("become")))

    def run_install(self, params):
        tasks = [{"name": "install", "ansible.builtin.package": {"name": params["packages"], "state": "present"}}]
        return self._adhoc(params, tasks, True)

    # ------------------------------------------------------- playbook runs
    def _in_repo(self, src: Path, rel: str, what: str) -> Path:
        p = (src / rel).resolve()
        if not p.is_relative_to(src.resolve()):
            raise PluginError(f"{what} {rel} is outside the repository")
        return p

    def _playbook_dirs(self, src: Path) -> list[Path]:
        return [self._in_repo(src, d, "playbook folder") for d in (self.settings.get("playbook_dirs") or ["playbooks"]) if str(d).strip()]

    def _playbook_list(self, src: Path) -> list[str]:
        out = []
        for d in self._playbook_dirs(src):
            if d.is_dir():
                out += sorted(str(p.relative_to(src.resolve())) for p in d.glob("*.y*ml") if p.is_file())
        return out

    def _commit(self, src: Path) -> str:
        if not (src / ".git").exists() or shutil.which("git") is None:
            return ""
        p = subprocess.run(["git", "-C", str(src), "rev-parse", "HEAD"], capture_output=True, text=True)
        return p.stdout.strip() if p.returncode == 0 else ""

    def _galaxy(self, src: Path) -> dict:
        """Install the repository's Galaxy requirements once per version of the file."""
        req = self.settings.get("requirements")
        if not req:
            return {}
        f = self._in_repo(src, req, "requirements file")
        if not f.is_file():
            raise PluginError(f"requirements file {req} not found")
        exe = shutil.which("ansible-galaxy")
        if exe is None:
            raise PluginError("ansible-galaxy isn't installed in this labdex instance")
        body = f.read_bytes()
        dest = Path(self.ctx.data_dir) / "galaxy" / hashlib.sha256(body).hexdigest()[:16]
        coll, roles = dest / "collections", dest / "roles"
        if not (dest / ".done").exists():
            import yaml
            data = yaml.safe_load(body) or {}
            cmds = []
            if isinstance(data, list) or data.get("roles"):
                cmds.append([exe, "role", "install", "-r", str(f), "-p", str(roles)])
            if isinstance(data, dict) and data.get("collections"):
                cmds.append([exe, "collection", "install", "-r", str(f), "-p", str(coll)])
            dest.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="labdex-galaxy-") as tmp:
                env = {**os.environ, "HOME": tmp, "ANSIBLE_NOCOLOR": "1"}
                for cmd in cmds:
                    self.log("$ ansible-galaxy " + " ".join(cmd[1:]).replace(str(dest) + "/", ""))
                    p = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=900, cwd=src)
                    for line in (p.stdout + p.stderr).splitlines():
                        self.log(line)
                    if p.returncode:
                        raise PluginError(f"ansible-galaxy failed ({p.returncode})")
            (dest / ".done").write_text(req + "\n")
        else:
            self.log(f"Galaxy requirements {req}: installed already")
        out = {"collections_path": coll}
        if roles.is_dir():
            out["roles_path"] = roles
        return out

    def _repo_kw(self, src: Path) -> dict:
        s = self.settings
        if "inventory_paths" not in inspect.signature(self.ctx.ansible).parameters:
            raise PluginError("playbook runs need a newer labdex (one whose plugin API has a repository's own inventory)")
        source = s.get("inventory_source") or "labdex"
        paths = [str(p).strip() for p in (s.get("inventory_paths") or []) if str(p).strip()]
        if source in ("repository", "both") and not paths:
            raise PluginError("name the repository's inventories (Repository inventories)")
        kw = {"labdex_inventory": source in ("labdex", "both"),
              "inventory_paths": [self._in_repo(src, p, "inventory") for p in paths] if source != "labdex" else None}
        if s.get("ansible_cfg"):
            kw["config_file"] = self._in_repo(src, s["ansible_cfg"], "ansible.cfg")
        kw.update(self._galaxy(src))
        return kw

    def _playbook_params(self, src: Path, params: dict) -> tuple[str, str, str]:
        pb = (params.get("playbook") or "").strip()
        if not pb:
            raise PluginError("name a playbook")
        path = self._in_repo(src, pb, "playbook")
        if not any(path.is_relative_to(d) for d in self._playbook_dirs(src)):
            raise PluginError(f"{pb} isn't in a playbook folder ({', '.join(self.settings.get('playbook_dirs') or ['playbooks'])})")
        if not path.is_file():
            raise PluginError(f"playbook {pb} not found")
        limit = (params.get("targets") or "").strip()
        if not limit and self.settings.get("require_limit", True):
            raise PluginError("give a limit (hosts or groups); write 'all' to run on every host")
        return pb, limit, (params.get("tags") or "").strip()

    def run_playbooks(self, params):
        src = self._require_source()
        found = self._playbook_list(src)
        for pb in found:
            self.log(pb)
        return {"playbooks": found, "commit": self._commit(src)}

    def _playbook_run(self, src: Path, pb: str, limit: str, tags: str, check: bool):
        kw = self._repo_kw(src)
        inv = None if not kw["labdex_inventory"] else self._inventory(self._machines())
        return self.ctx.ansible(pb, base_dir=src, inventory_override=inv, limit=limit or None, tags=tags or None,
                                check=check, diff=True, **kw)

    def plan_playbook(self, params):
        if self.settings.get("source") == "git":
            self.run_pull({})
        src = self._require_source()
        pb, limit, tags = self._playbook_params(src, params)
        commit = self._commit(src)
        target = f"{pb} on {limit or 'every host'}" + (f" (tags {tags})" if tags else "") + (f" at {commit[:10]}" if commit else "")
        if not self.settings.get("plan_with_check", True):
            return [Change("ansible", "playbook", pb, f"runs {target} (not checked)", None, None,
                           {"playbook": pb, "limit": limit, "tags": tags, "commit": commit})]
        self.log(f"--- check {target}")
        res = self._playbook_run(src, pb, limit, tags, check=True)
        if not res.ok:
            raise PluginError(f"check of {pb} failed (rc={res.rc}, failed={res.failed}, unreachable={res.unreachable})")
        if res.changed == 0:
            self.log("check mode reports nothing to change")
            return []
        # the check's output carries the --diff: it is what the reviewer approves
        return [Change("ansible", "playbook", pb, f"{res.changed} task(s) would change: {target}", None, _tail(res.output),
                       {"playbook": pb, "limit": limit, "tags": tags, "commit": commit})]

    def apply_playbook(self, changes, params):
        src = self._require_source()
        changed = 0
        for c in changes:
            d = c.data
            now = self._commit(src)
            if d.get("commit") and now != d["commit"]:
                raise PluginError(f"the repository moved from {d['commit'][:10]} to {now[:10] or '?'} since the plan; plan again")
            self.log(f"--- run {d['playbook']} on {d['limit'] or 'every host'}")
            res = self._playbook_run(src, d["playbook"], d["limit"], d["tags"], check=False)
            if not res.ok:
                raise PluginError(f"{d['playbook']} failed (rc={res.rc}, failed={res.failed}, unreachable={res.unreachable})")
            changed += res.changed
        return {"changed": changed}


def _tail(text: str, limit: int = 20000) -> str:
    return text if len(text) <= limit else "… (start cut)\n" + text[-limit:]
