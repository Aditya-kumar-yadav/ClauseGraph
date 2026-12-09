# Remote Work & AI Engineering Tooling Policy (AI & Remote v1.9)
- **Document ID:** `DOC-AIREMOTE`
- **Domain:** Engineering Operations
- **Version:** 1.9
- **Effective Date:** 2026-04-01

## Section 2 — AI Coding Assistants & Model Usage

### [AI-2.1] Local Open-Weights Model Usage
Engineers and contractors may run approved local open-weights models on encrypted company laptops without external network transfer.
- **Effect:** ALLOW
- **Priority:** 25
- **Actors:** FullTimeEmployee, Contractor, EngineeringLead
- **Actions:** UseLocalLLM
- **Requires:** AnonymizedDataOnly
- **Controls:** ISO27001-A.8.2

### [AI-3.1] Redacted Code Assistance via External LLMs
Full-time engineers may send redacted source snippets to external LLMs, subject to security and privacy governance rules.
- **Effect:** ALLOW
- **Priority:** 55
- **Actors:** FullTimeEmployee, EngineeringLead
- **Actions:** UseExternalLLM
- **Requires:** AnonymizedDataOnly
- **Overrides:** PRIV-4.4 (AI policy supersedes general gateway allowances when evaluating redacted snippet permissions)
- **Controls:** SOC2-CC6.7

### [AI-3.4] Contractor Prohibition on External LLM Code Paste
External contractors are prohibited from pasting proprietary repository code or customer schemas into public external LLM endpoints.
- **Effect:** DENY
- **Priority:** 95
- **Actors:** Contractor
- **Actions:** UseExternalLLM
- **Controls:** SOC2-CC6.7, ISO27001-A.5.19

## Section 3 — Incident Response & Emergency Exemptions

### [REM-3.4] Emergency On-Call MFA Bypass Exemption
During an active Severity-1 outage, Engineering Leads are temporarily exempted from standard MFA checks on recovery consoles to restore service.
- **Effect:** ALLOW
- **Priority:** 75
- **Actors:** EngineeringLead
- **Actions:** BypassMFA
- **When:** EmergencyIncidentDeclared
- **Exempts:** EngineeringLead
- **Overrides:** SEC-6.1 (Emergency incident recovery overrides baseline MFA denial for EngineeringLead)
- **Controls:** SOC2-CC6.1

### [REM-3.6] Contractor Remote Export During Outage
During declared incidents, contractors assisting on-call may access logs via Zero-Trust VPN but remain blocked from exporting customer PII.
- **Effect:** DENY
- **Priority:** 92
- **Actors:** Contractor
- **Actions:** ExportCustomerPII
- **When:** EmergencyIncidentDeclared
- **Requires:** ZeroTrustVPN
- **Overrides:** SEC-2.4 (Standing contractor export permission is suspended during declared security incidents)
- **Controls:** SOC2-CC6.1, GDPR-Art32
