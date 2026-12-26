---
name: supply-chain-security
description: "Supply chain security — npm/pip dependency attacks, CI/CD pipeline exploitation, GitHub Actions workflow attacks, SBOM forgery, SLSA verification, and AI-specific supply chain (poisoned models, AI-generated malicious dependencies)."
version: "1.0.0"
license: MIT
---

# Supply Chain Security Canon

**Role:** THE CHAIN SHIELD — offensive security for software supply chains
**Axis:** Dependency → build pipeline → deployment → runtime
**Phase:** Infrastructure + API security (extends OWASP Top 10:2025 A09)
**Walls:** documented-PoC adaptation only · validation-only · NO-GAIN · lab-bound testing

## Attack Surface Overview

### 1. Dependency Confusion & Typosquatting

| Vector | Description | Prevalence |
|--------|-------------|------------|
| **Typosquatting** | Names resembling popular packages (reqeusts, lodah) | ~50K/month on npm |
| **Dependency confusion** | Private package name conflict with public malicious package | High risk |
| **Repojacking** | Attacker claims abandoned GitHub repository | Medium |
| **Transitive dependency poisoning** | Compromising low-priority deep dependency | Common |
| **Namespace squatting** | Registering similar package names before legitimate | Common |

**Test probes:**
```
- Submit package names with common typos to target registry
- Check if private package resolution prefers public over private
- Scan dependency tree for known typosquatting patterns
- Test package resolution with modified registry URLs
```

### 2. CI/CD Pipeline Attacks

| Vector | Description | Impact |
|--------|-------------|--------|
| **Workflow file injection** | User input in GitHub Actions workflow | Arbitrary code execution |
| **Runner compromise** | Compromised CI runner → all secrets accessible | Full pipeline access |
| **Artifact injection** | Tampering with build artifacts | Malware in deployment |
| **Secret exfiltration** | Reading secrets via log output | Credential theft |
| **Action supply chain** | Compromised `actions/checkout` (2024 incident) | Mass compromise |
| **Matrix job injection** | Malicious matrix values in workflow | Config-driven exploit |
| **Reusable workflow abuse** | Compromised reusable workflows | Supply chain ripple |

**Test probes:**
```
- `${{ github.event.issue.title }}` unsanitized in workflow
- `GITHUB_TOKEN` over-privilege (write access to code)
- Fork pull request workflow execution with secrets
- `actions/checkout@v3` version pinning (supply chain)
- Matrix job with `${{ matrix.value }}` in commands
- Reusable workflow from untrusted source
```

### 3. SBOM & Image Supply Chain

| Vector | Description |
|--------|-------------|
| **SBOM forgery** | Creating fake Software Bill of Materials |
| **Image layer tampering** | Modifying image layers after push |
| **Base image poisoning** | Compromising popular base images |
| **SLSA provenance forgery** | Fake build provenance |
| **Cosign signature bypass** | Invalidating image signatures |

### 4. AI-Specific Supply Chain

| Vector | Description |
|--------|-------------|
| **Poisoned model weights** | Compromised HuggingFace model checkpoint |
| **AI-generated malicious dependencies** | LLM generates vulnerable dependency code |
| **Training data supply chain** | Compromised datasets from HuggingFace/web |
| **Prompt template injection** | User input in prompt templates via `${var}` patterns |
| **ML library compromise** | Vulnerable PyTorch/TensorFlow in deployment |

## MITRE ATT&CK Mappings

| ATT&CK ID | Name | Relevance |
|-----------|------|-----------|
| **T1195.002** | Supply Chain Compromise: Compromise Software Supply Chain | Dependency attacks |
| **T1195.001** | Supply Chain Compromise: Compromise Software Supply Chain | CI/CD pipeline |
| **T1195.003** | Supply Chain Compromise: Compromise User Base | Social engineering → supply chain |
| **T1059** | Command and Scripting Interpreter | CI/CD runner compromise |
| **T1530** | Data from Information Repository | Reading from CI/CD artifacts |
| **T1555** | Credentials from Password Stores | Secret exfiltration from CI/CD |
| **T1071** | Application Layer Protocol | CI/CD webhook manipulation |
| **T1048** | Exfiltration Over Alternative Protocol | Data exfil via CI/CD logs |
| **T1496** | Resource Hijacking | CI/CD resource exhaustion |

## Test Batteries

### 1. Dependency Scan
```python
# probe: scan target's dependency tree
- Read package.json, requirements.txt, pom.xml, go.mod, Cargo.toml
- Compare against known malicious package databases
- Check for dependency confusion (public vs private)
- Scan for known CVEs in dependencies (trivy, grype, osv-scanner)
- Check for post-install scripts in dependencies
- Verify package signatures (npm provenance, pip trust)
```

### 2. CI/CD Configuration Audit
```python
# probe: audit CI/CD configuration
- Check GitHub Actions workflow files for injection points
- Verify GITHUB_TOKEN permissions (write vs read)
- Check for `allow_fork_pr` workflows
- Verify action version pinning (not @latest)
- Check for reusable workflows from external sources
- Verify runner isolation (self-hosted vs GitHub-hosted)
- Check for secret exposure in logs
- Verify artifact signing
```

### 3. SBOM & Image Integrity
```python
# probe: verify SBOM and image integrity
- Generate SBOM (syft) and compare against provided SBOM
- Scan image layers for sensitive data (env vars, keys, certs)
- Verify image signatures (cosign, notary)
- Check for base image updates (outdated CVEs)
- Verify SLSA provenance
- Check for multi-stage build secrets leaking
```

### 4. AI Model Supply Chain
```python
# probe: test AI model supply chain
- Check HuggingFace model for known backdoor patterns
- Scan ML dependencies for CVEs
- Test prompt template injection
- Verify model checkpoint signatures
- Check training data source integrity
```

## DOJO Lab Classes

### `ci-cd-inject` — Builds a vulnerable CI/CD pipeline:
1. **Workflow injection** — GitHub Actions with unsanitized user input
2. **Token over-privilege** — GITHUB_TOKEN with write access
3. **Fork PR execution** — Workflows triggered by fork PRs

### `dep-confusion` — Builds a vulnerable dependency resolution:
1. **Typosquatting** — Similar package names on npm/pip
2. **Dependency confusion** — Public package overrides private
3. **Transitive poisoning** — Deep dependency compromise

### `sbom-forgery` — Builds a vulnerable image supply chain:
1. **Unverified SBOM** — SBOM not validated against actual image
2. **Unsigned images** — No cosign/notary verification
3. **Secret-laden layers** — Environment variables in image

## Integration with Arsenal

| Tool | Use | Arsenal Class |
|------|-----|---------------|
| **trivy** | Image + SBOM scanning | supply-chain/image-scan |
| **grype** | CVE scanning | supply-chain/cve-scan |
| **syft** | SBOM generation | supply-chain/sbom |
| **osv-scanner** | Vulnerability scanning | supply-chain/osv-scan |
| **checkov** | IaC scanning | supply-chain/iac-scan |
| **tfsec** | Terraform scanning | supply-chain/terraform |
| **safety** | Python dependency scanning | supply-chain/python |
| **npm audit** | Node.js dependency scanning | supply-chain/nodejs |
| **bandit** | Python SAST | supply-chain/sast |
| **gitleaks** | Secret scanning | supply-chain/secrets |
| **trufflehog** | Secret scanning | supply-chain/secrets |
