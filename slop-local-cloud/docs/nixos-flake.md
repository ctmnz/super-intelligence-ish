# NixOS Flake Guide

This project includes a reproducible Nix flake ([flake.nix](../flake.nix) and [flake.lock](../flake.lock)) supporting `x86_64-linux` and `aarch64-linux`. It provides every tool required to run the LocalCloud EC2 backend, QEMU/KVM VMs, custom Go Terraform provider, and Ansible playbooks—plus an optional **NixOS system module** for host-level KVM and `virbr0` bridge networking.

---

## Included Software (`devShells.<system>.default`)

Entering `nix develop` provides a self-contained environment with `allowUnfree = true` configured automatically for Terraform:

| Category | Packages | Key Binaries |
| :--- | :--- | :--- |
| **Backend** | `python313`, `uv`, `sqlite` | `python3`, `uv`, `sqlite3` |
| **Virtualization** | `qemu_kvm` *(x86_64)* / `qemu` *(aarch64)* | `qemu-system-x86_64`, `qemu-img` |
| **Terraform + Provider** | `terraform`, `go` | `terraform`, `go` |
| **Ansible** | `ansible` | `ansible`, `ansible-playbook` |
| **Networking & CLI Utilities** | `openssh`, `iproute2`, `curl`, `jq`, `gnupg`, `redis`, `gnumake` | `ssh`, `ssh-keygen`, `ip`, `curl`, `jq`, `gpg`, `redis-cli`, `make` |

The shell's `shellHook` prints installed tool versions on startup along with live status checks for `/dev/kvm` and `/etc/qemu/bridge.conf`.

> **First-Run Note:** Because HashiCorp Terraform uses the unfree BSL 1.1 license, it is not cached on `cache.nixos.org` and will be compiled locally on the first `nix develop` run. Once built, it stays cached in `/nix/store` and subsequent shell startups are instant.

---

## Important: Keep `flake.nix` & `flake.lock` Git-Tracked

In Nix flakes, if a directory is not a Git repository (or `flake.nix` is untracked), Nix copies the entire directory tree into `/nix/store`. Because `data/` contains large `.qcow2` disk images and live QEMU Unix sockets (`qmp.sock`, `serial.sock`), copying it will fail with `file '/qmp.sock' has an unsupported type`.

Keeping the project initialized with Git (`git init`) and staging `flake.nix` + `flake.lock` ensures Nix evaluates **only git-tracked files** and automatically ignores `.gitignore`d directories (`data/`, `.venv/`, `*.sock`, `*.qcow2`):

```bash
git add flake.nix flake.lock
```

---

## Quick Usage

### 1. Enter the Development Shell

```bash
nix develop
```

If you use **direnv**, [.envrc](../.envrc) (`use flake`) is already included—allow it once:

```bash
direnv allow
```

### 2. Run Project Apps Directly via `nix run`

```bash
# Sync Python dependencies and start the LocalCloud EC2 web console (http://127.0.0.1:8000)
nix run .#server

# Build and install the custom Go Terraform provider locally
nix run .#install-provider

# Run the Python pytest suite
nix run .#test
```

---

## Verification Commands

Validate all flake outputs (`devShells`, `apps`, `nixosModules`) and verify every tool inside the Nix dev shell:

```bash
# Inspect all flake outputs
nix flake show

# Validate derivations, apps, and the NixOS module
nix flake check --no-build

# Verify all 17 binaries resolve from /nix/store inside nix develop
nix develop --command bash -c '
for bin in python3 uv sqlite3 qemu-system-x86_64 qemu-img terraform go ansible ansible-playbook ssh ssh-keygen ip curl jq gpg redis-cli make; do
  printf "  %-20s -> %s\n" "$bin" "$(which "$bin")"
done
'
```

---

## Optional: NixOS Host Module (`nixosModules.default`)

A Nix `devShell` supplies all user-space binaries, while host kernel features (`/dev/kvm`, `virbr0` NAT/DHCP bridge, and setuid `qemu-bridge-helper`) are configured at the NixOS system level.

Import `local-cloud.nixosModules.default` in your NixOS system `flake.nix` to enable everything declaratively:

```nix
{
  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    local-cloud.url = "path:/home/daniel/GEMINI-NEON-experiments/local-cloud";
  };

  outputs = { nixpkgs, local-cloud, ... }: {
    nixosConfigurations.my-host = nixpkgs.lib.nixosSystem {
      system = "x86_64-linux";
      modules = [
        ./configuration.nix
        local-cloud.nixosModules.default
        {
          services.local-cloud = {
            enable = true;
            bridges = [ "virbr0" ];
            users = [ "daniel" ];
          };
        }
      ];
    };
  };
}
```

This configures:
- `virtualisation.libvirtd.enable = true` (creates `virbr0` with `192.168.122.1/24` NAT + DHCP)
- `/etc/qemu/bridge.conf` with `allow virbr0`
- Setuid root `/run/wrappers/bin/qemu-bridge-helper`
- `kvm` and `libvirtd` group membership for the listed `users`
