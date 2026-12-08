# Ansible runner

[![Release](https://github.com/labdex-app/labdex-plugin-ansible/actions/workflows/release.yml/badge.svg)](https://github.com/labdex-app/labdex-plugin-ansible/actions/workflows/release.yml) [![Buy Me a Coffee](https://img.shields.io/badge/buy%20me%20a%20coffee-bitsandbricks-7c3aed?logo=buymeacoffee&logoColor=white&labelColor=181b20)](https://buymeacoffee.com/bitsandbricks)

A [labdex](https://github.com/labdex-app/labdex) plugin. Runs the playbooks and roles of each host's features, with the feature tree's merged variables. Plan = --check --diff, apply = the real run. Also runs single commands and package installs on a host.

**Version** 1.1 · **Works with** labdex >=1.3,<2 · **Plugin id** `ansible`

> [!WARNING]
> Built with AI, for home labs only: labdex and its plugins were written largely with an AI
> coding assistant (Claude), directed and reviewed by a human. They haven't had an independent
> security audit and may contain security problems. Run them on a trusted home network.

## Install

It ships with labdex: **Plugins › Marketplace**, then *Install* (nothing is downloaded). Updates arrive through the official Marketplace (signed with the labdex project key).

## Settings

| Setting | Notes |
| --- | --- |
| Playbooks come from |  |
| Folder | Folder with playbooks (and roles/ for roles). For git: where the checkout goes; empty = inside labdex's data folder. |
| Git repository | e.g. git@github.com:me/homelab-ansible.git |
| Branch |  |
| Git deploy key | Read-only deploy key for the repository |
| SSH user |  |
| SSH private key | Pick a global secret to share one key between modules |
| Connection |  |
| Use sudo |  |
| Check SSH host keys |  |
| Ansible Vault password | For files encrypted with ansible-vault in the playbooks. Pick a global secret to share it. |
| Vault id | Only if your files use a vault id (ansible-vault --vault-id NAME@…) |
| Plan with --check --diff | Turn off for playbooks that can't run in check mode; the plan then only lists what would run |
| Git server host keys | known_hosts lines of the git server (ssh-keyscan gitlab.com). With them the host key is checked; without, the first key seen is accepted |
| Inventory for playbook runs | labdex: the inventory labdex generates. repository: the repository's own inventory below. both: labdex's first, the repository's after it (the repository wins on conflicts) |
| Repository inventories | Paths in the repository, e.g. ansible/inventory/home. Several are read in order |
| Repository ansible.cfg | Path in the repository, e.g. ansible.cfg. Its host key checking setting is overridden by 'Check SSH host keys' |
| Galaxy requirements | Path in the repository, e.g. ansible/requirements.yml. Installed before each plan into labdex's data folder, once per version of the file |
| Playbook folders | Folders in the repository whose playbooks 'Run a playbook' may start, e.g. ansible/playbooks |
| Playbook runs need a limit | A run names the hosts or groups it is for (--limit); 'all' must be written out |
| SOPS age key | For SOPS-encrypted files in the repository (community.sops). Use a key only for what Ansible needs, not your Flux key |

## Actions

- **Check setup** (run): Checks ansible-playbook and that every playbook the features name exists
- **Pull repository** (run): git clone / pull (source: git)
- **Apply features** (plan): Every host's features, ancestors first. Optionally only one branch of the tree.
- **Apply this host's features** (plan)
- **Run a command** (run)
- **Install packages** (run)
- **List playbooks** (run): The playbooks 'Run a playbook' may start, from the playbook folders
- **Run a playbook** (plan): A playbook of the repository as it is, with its own inventory and ansible.cfg if set. Plan = --check --diff at the current commit, apply = the real run at that same commit

## A repository as it is

Point the runner at an infrastructure repository and it runs that repository's playbooks the way
you would by hand, so labdex is never the only way to run them:

```text
Playbooks come from:          git (or a folder)
Inventory for playbook runs:  repository
Repository inventories:       ansible/inventory/home
Repository ansible.cfg:       ansible.cfg
Galaxy requirements:          ansible/requirements.yml
Playbook folders:             ansible/playbooks
SOPS age key:                 (a vault secret)
```

*Run a playbook* with `ansible/playbooks/base.yml` and a host or group plans with `--check --diff`
at the current commit; the diff is what you approve. The apply runs the same playbook at the same
commit, or refuses if the repository moved in between. For SOPS files, install the
`community.sops` collection through the requirements file and keep a separate age key for what
Ansible needs. Use one integration per environment (`home`, `public-prod`, `public-test`), each in
its site with its own inventory path, credentials and approval policy.

## Releasing

Bump `version` in `plugin.yaml`, add a `## <version>` section to `CHANGELOG.md`, commit, then
publish a GitHub release tagged `v<version>` (web UI, or `gh release create v<version> --target main --notes ""`).
The release workflow signs the plugin with the `LABDEX_SIGNING_KEY` secret, attaches the zip and
`CHANGELOG.md` to the release and puts that version's CHANGELOG section into its description.
Files listed in `.releaseignore` stay out of the zip.
