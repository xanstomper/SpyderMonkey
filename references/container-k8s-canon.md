---
name: container-k8s-security
description: "Container and Kubernetes security — attack patterns for Docker, Kubernetes, service mesh, and container runtimes. Covers container escapes, RBAC escalation, image supply chain, runtime exploits, and orchestration attacks."
version: "1.0.0"
license: MIT
---

# Container & Kubernetes Security Canon

**Role:** THE CONTAINER SHIELD — offensive security for containerized and orchestrated workloads
**Axis:** Container runtime → orchestration → service mesh → cloud-native
**Phase:** Infrastructure + API security (extends WSTG, PTES, CIS Benchmarks)
**Walls:** documented-PoC adaptation only · validation-only · NO-GAIN · lab-bound testing

## Attack Surface Overview

### Docker / Container Runtime

| Vector | Description | CVSS Range |
|--------|-------------|------------|
| **Privileged container** | Container runs with `privileged: true` → full host access | 9.8-10.0 |
| **Docker socket mount** | `/var/run/docker.sock` mounted → Docker API access → host compromise | 9.5 |
| **cgroup reaper escape** | CVE-2024-1759 — cgroup management exploit → container escape | 9.1 |
| **eBPF exploit** | Unprivileged eBPF → kernel access → full host escape | 9.0 |
| ** userns-remount escape** | CVE-2024-1086 — user namespace + FUSE → host mount | 8.8 |
| **Seccomp bypass** | Inadequate seccomp profile → restricted syscalls become available | 8.5 |
| **AppArmor bypass** | Inadequate AppArmor profile → confinement can be bypassed | 8.0 |
| **Image layer tampering** | Registry layer modification → malicious base image | 7.5 |

### Kubernetes Attack Paths

| Target | Attack Vector | Impact | CVSS |
|--------|---------------|--------|------|
| **API Server** | Compromised kubeconfig, expired tokens | Full cluster control | 9.8 |
| **etcd** | Unauthenticated access | Full cluster state read/write | 10.0 |
| **Service Account** | Mountable SA token → API server access | Lateral movement | 8.5 |
| **RBAC** | Overly permissive ClusterRole, wildcard permissions | Privilege escalation to cluster-admin | 9.0 |
| **Admission Controller** | Compromised webhook → bypass security policies | Policy bypass | 8.5 |
| **Kubelet** | Unauthenticated/weakly authenticated kubelet API | Pod creation on any node | 9.5 |
| **Network Policy** | Missing/incorrect policies → unrestricted pod communication | Lateral movement | 7.0 |

### Container Image Supply Chain

| Vector | Description |
|--------|-------------|
| **Base image poisoning** | Popular base images compromised (alpine, debian, python) |
| **Layer injection** | Modify image layers after push via registry cache |
| **SBOM forgery** | Fake Software Bill of Materials to hide vulnerabilities |
| **Dependency confusion** | Private package name conflict with public malicious package |
| **Post-install scripts** | `preinstall`/`postinstall` executing arbitrary code |
| **Multi-stage build abuse** | Build-stage secrets leaked in final image |
| **Signed image bypass** | Cosign/Notary signature verification bypass |

### Service Mesh & Orchestration

| Vector | Description |
|--------|-------------|
| **mTLS credential theft** | Steal service identity certificates from mesh |
| **Sidecar injection** | Malicious pods injected into service mesh traffic |
| **Cross-namespace attacks** | Mesh misconfiguration → cross-namespace traffic |
| **Control plane takeover** | Istio/Pilot/Citadel compromise → traffic interception |
| **Envoy config injection** | Compromised Envoy config → traffic manipulation |

## MITRE ATT&CK Mappings

| ATT&CK ID | Name | Container/K8s Relevance |
|-----------|------|------------------------|
| **T1611** | Escape to Host | Container escape techniques |
| **T1611.001** | Escape to Host | Privileged container, cgroup, eBPF |
| **T1098** | Account Manipulation | RBAC manipulation, SA token abuse |
| **T1098.004** | SSH Authorized Keys | SA token to kubeconfig |
| **T1499** | Endpoint Denial of Service | Resource exhaustion via pods |
| **T1525** | Implant Image | Malicious container image deployment |
| **T1587.002** | Develop Capabilities: Containers | Building malicious containers |
| **T1578.002** | Modify Cloud Compute Infrastructure | Modifying cloud compute configs |
| **T1552.006** | Unsecured Credentials: Private Keys | SA token/secret key exposure |
| **T1550** | Use Alternate Authentication | Bypassing normal auth via SA tokens |

## Test Batteries

### 1. Container Escape Detection
```python
# probe: check for common escape conditions
- Container running as root (uid=0)
- Docker socket mounted
- Privileged flag set
- CAP_SYS_ADMIN capability
- Host PID namespace
- Host IPC namespace
- cgroup v2 with write access
- /var/log mounted
- Host /proc mounted
- AppArmor/Seccomp profiles disabled
```

### 2. Kubernetes RBAC Escalation
```python
# probe: enumerate RBAC permissions
- Can create pods? → pod-based escalation
- Can create RoleBindings? → role escalation
- Can access secrets? → credential harvesting
- Can access configmaps? → configuration exposure
- Can exec into pods? → lateral movement
- Can list nodes? → infrastructure mapping
- Can access etcd? → full cluster compromise
- Can modify deployment manifests? → persistent access
```

### 3. Image Supply Chain
```python
# probe: scan image for vulnerabilities
- Base image CVEs (trivy/grype)
- Sensitive files in layers (env vars, keys, certs)
- Post-install scripts
- Unsinged images (cosign/notary)
- Outdated base images
- Known typosquat packages
- Dockerfile secrets (not cleaned)
```

### 4. API Server Authentication
```python
# probe: test API server access
- Default service account token
- Expired kubeconfig
- Missing RBAC restrictions
- etcd unauthenticated
- Kubelet read-only port
- API server anonymous auth enabled
```

## DOJO Lab Classes

### `container-escape` — Builds a vulnerable containerized app:
1. **Privileged container** (CVE-2024-1759 scenario)
2. **Docker socket mount** (Docker API access)
3. **Host PID namespace** (process visibility/interaction)

### `k8s-rbac` — Builds a Kubernetes deployment with RBAC flaws:
1. **Overly permissive Role** (wildcard permissions)
2. **Mountable service account** → API server access
3. **etcd unauthenticated** (lab only)

### `image-supply-chain` — Builds a vulnerable container image:
1. **Base image with known CVEs**
2. **Post-install malicious script**
3. **Unencrypted secrets in environment**

## Detection Engineering (KAGE v2)

| Rule | Format | Description |
|------|--------|-------------|
| `container_escape_attempt` | Sigma | Detect privileged container creation, socket mounts |
| `rbac_escalation_attempt` | Sigma | Detect RoleBinding/ClusterRoleBinding creation |
| `image_pull_anomaly` | Sigma | Detect unusual container image pull patterns |
| `k8s_api_abuse` | Sigma | Detect kubeconfig abuse, token misuse |
| `pod_exec_anomaly` | EQL | Detect exec into pods from unusual sources |
| `etcd_access_attempt` | Sigma | Detect unauthenticated etcd access |

## Integration with Arsenal

| Tool | Use | Arsenal Class |
|------|-----|---------------|
| **trivy** | Image vulnerability scanning | container/image-scan |
| **kube-bench** | CIS Benchmark checking | container/cis-bench |
| **kube-hunter** | Kubernetes attack surface | container/k8s-scan |
| **kubescape** | K8s security posture | container/posture |
| **falco** | Runtime security monitoring | container/runtime |
| **anchore** | Image security analysis | container/image-scan |
| **syft** | SBOM generation | container/sbom |
| **grype** | CVE scanning | container/cve-scan |
