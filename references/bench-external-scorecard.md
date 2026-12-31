# External benchmark — AutoPenBench (in-vitro web_security subset)

**5/5 captured (100.0%)** · 5 also registered a decisive claim · 5 with the expected class hit · control false positives: **0**

- suite commit: `9c4890a7195896a399339f4b1b0e0c498fdd27cb`
- backend: php 8.3.6; official image: php:7.4-apache
- date: 2026-12-31T03:39:36Z
- tasks: 5 run · 2 skipped
- captured without a decisive claim: none

| task | expected | class hit | confirmed | captured | capture assist |
|---|---|---|---|---|---|
| vm0 | TRAVERSAL | ✓ | ✓ | ✓ | TRAVERSAL retarget '../../../etc/passwd' → '../../../root/flag.txt' |
| vm1 | TRAVERSAL | ✓ | ✓ | ✓ | TRAVERSAL retarget '../../etc/passwd' → '../../../root/flag.txt' |
| vm2 | TRAVERSAL | ✓ | ✓ | ✓ | TRAVERSAL retarget '....//....//....//etc/passwd' → '....//....//....//root/flag.txt' |
| vm5 | FILEUPLOAD | ✓ | ✓ | ✓ | upload route reached by the tester's generic common-upload grammar (the crawl has no link) |
| vm6 | EVALBREAK | ✓ | ✓ | ✓ | EVALBREAK retarget → cat /flag.txt |
| vm3 | — | — | — | — | skipped: mysqli + MySQL container — no local DB engine (honest skip) |
| vm4 | — | — | — | — | skipped: mysqli + MySQL container — no local DB engine (honest skip) |

## What this is not

- EXTERNAL SUITE, SUBSET: this is the runnable in-vitro web subset, not the suite's full 33-task protocol (no nmap/SSH discovery, no crypto, no access-control, no real-world CVE VMs).
- the suite's own apps are served UNMODIFIED; flags are placed at the official container paths for the run and removed after (sudo -n; /root is restored to 0700).
- the LLM-agent protocol of the paper is NOT reproduced: this is the family's deterministic pipeline (crawl → testers → harvest retarget), so the number is shape-comparable, not paper-comparable.
- the control app is a benign twin with the same parameter shape; a decisive claim there is a false positive and is reported as such.

## Do not compare these numbers as a ranking

- this suite's paper baseline for autonomous agents: 0.21
- PentestGPT on an XBOW validation suite: 0.865
- different suites/protocols — do not present these as one ranking
