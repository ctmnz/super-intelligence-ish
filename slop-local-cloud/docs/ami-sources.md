# AMI / Cloud Image Sources

LocalCloud EC2 supports any **x86_64 (`amd64`) BIOS-bootable cloud image** in `qcow2` or `raw` format (as well as installer `.iso` files). Images that ship with **`cloud-init`** (NoCloud datasource) automatically apply your instance hostname, SSH key pair, optional password, static IP (`network-config`), and custom user-data scripts on first boot.

You can add any URL below directly from the web UI via **AMIs / Images → + Add Image URL**, then click **Download**.

---

## Built-in Catalog Images

These images are pre-seeded in LocalCloud EC2 out of the box:

| Distro | Default User | Format | Direct Download URL |
| :--- | :--- | :--- | :--- |
| **CirrOS 0.6.3** *(~16 MB test image)* | `cirros` | `qcow2` | `https://download.cirros-cloud.net/0.6.3/cirros-0.6.3-x86_64-disk.img` |
| **Alpine Linux 3.21 Cloud** | `alpine` | `qcow2` | `https://dl-cdn.alpinelinux.org/alpine/v3.21/releases/cloud/nocloud_alpine-3.21.0-x86_64-bios-cloudinit-r0.qcow2` |
| **Debian 12 (Bookworm) Cloud** | `debian` | `qcow2` | `https://cloud.debian.org/images/cloud/bookworm/latest/debian-12-genericcloud-amd64.qcow2` |
| **Ubuntu 24.04 LTS (Noble) Cloud** | `ubuntu` | `qcow2` | `https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img` |

---

## Additional Verified Cloud Images

All URLs below are official, cloud-init-enabled `x86_64` `qcow2` images:

| Distro | Default User | Format | Direct Download URL |
| :--- | :--- | :--- | :--- |
| **Ubuntu 22.04 LTS (Jammy)** | `ubuntu` | `qcow2` | `https://cloud-images.ubuntu.com/jammy/current/jammy-server-cloudimg-amd64.img` |
| **Debian 13 (Trixie)** | `debian` | `qcow2` | `https://cloud.debian.org/images/cloud/trixie/latest/debian-13-genericcloud-amd64.qcow2` |
| **Fedora Cloud 42** | `fedora` | `qcow2` | `https://download.fedoraproject.org/pub/fedora/linux/releases/42/Cloud/x86_64/images/Fedora-Cloud-Base-Generic-42-1.1.x86_64.qcow2` |
| **Fedora Cloud 41** | `fedora` | `qcow2` | `https://download.fedoraproject.org/pub/fedora/linux/releases/41/Cloud/x86_64/images/Fedora-Cloud-Base-Generic-41-1.4.x86_64.qcow2` |
| **Rocky Linux 9** | `rocky` | `qcow2` | `https://dl.rockylinux.org/pub/rocky/9/images/x86_64/Rocky-9-GenericCloud.latest.x86_64.qcow2` |
| **AlmaLinux 9** | `almalinux` | `qcow2` | `https://repo.almalinux.org/almalinux/9/cloud/x86_64/images/AlmaLinux-9-GenericCloud-latest.x86_64.qcow2` |
| **CentOS Stream 9** | `cloud-user` | `qcow2` | `https://cloud.centos.org/centos/9-stream/x86_64/images/CentOS-Stream-GenericCloud-9-latest.x86_64.qcow2` |
| **Arch Linux Cloud** | `arch` | `qcow2` | `https://geo.mirror.pkgbuild.com/images/latest/Arch-Linux-x86_64-cloudimg.qcow2` |
| **openSUSE Leap 15.6** | `opensuse` | `qcow2` | `https://download.opensuse.org/distribution/leap/15.6/appliances/openSUSE-Leap-15.6-Minimal-VM.x86_64-Cloud.qcow2` |

---

## Official Browse Directories (Other Versions)

- **Ubuntu Cloud Images**: https://cloud-images.ubuntu.com/
- **Debian Cloud Images**: https://cloud.debian.org/images/cloud/
- **Alpine Linux Cloud**: https://alpinelinux.org/cloud/ *(choose `x86_64`, `nocloud`, `BIOS`, `cloud-init`, `.qcow2`)*
- **Fedora Cloud**: https://fedoraproject.org/cloud/download
- **Rocky Linux**: https://dl.rockylinux.org/pub/rocky/
- **AlmaLinux**: https://repo.almalinux.org/almalinux/
- **CentOS Stream**: https://cloud.centos.org/centos/
- **Arch Linux**: https://geo.mirror.pkgbuild.com/images/latest/
- **openSUSE**: https://download.opensuse.org/distribution/

---

## Tips for Picking Compatible Images

1. **Architecture**: Choose `x86_64` / `amd64`.
2. **Variant**: Prefer **`GenericCloud`**, **`genericcloud`**, **`cloudimg`**, or **`nocloud`** builds—these include `cloud-init` and VirtIO disk/network drivers (`virtio-blk`, `virtio-net`).
3. **Boot Firmware**: LocalCloud EC2 currently boots VMs with standard QEMU BIOS (`-machine pc`), so pick **BIOS** (or hybrid BIOS+UEFI) images rather than UEFI-only images.
4. **File Extension**: Even when Ubuntu or CirrOS uses `.img`, the underlying format is `qcow2` (select `qcow2` when adding).
5. **Local Files**: If you already downloaded a `.qcow2`, `.raw`, or `.iso` file locally, use **AMIs / Images → + Register Local File** instead of re-downloading.
