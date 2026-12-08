# Ansible runner

## Unreleased
- **Run a playbook**: any playbook of the repository as it is, with the repository's own inventory
  (*Inventory for playbook runs*: labdex, repository or both), its `ansible.cfg`, its Galaxy
  requirements (installed once per version of the file) and SOPS files (*SOPS age key*, for this
  run only). The plan is `--check --diff` at the current commit and always needs an approval; the
  apply refuses when the repository moved since. Only playbooks in *Playbook folders* can run, and
  a run names its hosts or groups unless *Playbook runs need a limit* is off. *List playbooks*
  shows what can run. Needs a labdex whose plugin API takes a repository's inventory.
- **Git server host keys**: with them, *Pull repository* checks the server's key instead of
  accepting the first one it sees.

## 1.1
- First release as its own repository.
