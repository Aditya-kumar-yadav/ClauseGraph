# Enterprise Information Security Policy (InfoSec v4.2)
- **Document ID:** `DOC-INFOSEC`
- **Domain:** Security
- **Version:** 4.2
- **Effective Date:** 2026-01-15

## Section 1 — Identity & Authentication

### [SEC-1.1] Mandatory Multi-Factor Authentication
All workforce members must authenticate with phishing-resistant MFA before accessing corporate infrastructure or production systems.
- **Effect:** DENY
- **Priority:** 10
- **Actors:** FullTimeEmployee, Contractor, EngineeringLead
- **Actions:** BypassMFA
- **Requires:** ZeroTrustVPN
- **Controls:** SOC2-CC6.1, ISO27001-A.8.5

### [SEC-1.2] Privileged Production Database Access
Direct connections to production databases require an active Zero-Trust VPN session and hardware-backed MFA verification.
- **Effect:** ALLOW
- **Priority:** 20
- **Actors:** FullTimeEmployee, EngineeringLead
- **Actions:** AccessProdDB
- **Requires:** ZeroTrustVPN, HardwareMFA
- **Controls:** SOC2-CC6.1, SOC2-CC6.6

### [SEC-1.3] Encryption Key Rotation Cadence
Production encryption keys must only be rotated by authorized security personnel under dual-control approval.
- **Effect:** ALLOW
- **Priority:** 30
- **Actors:** SecurityAuditor, EngineeringLead
- **Actions:** RotateEncryptionKeys
- **Requires:** DualControlApproval, HardwareMFA
- **Controls:** SOC2-CC6.7, ISO27001-A.8.24

### [SEC-1.4] Prohibition on Unencrypted Cloud Deployments
Deploying customer-facing workloads without TLS 1.3 in transit and AES-256 at rest is strictly forbidden across all environments.
- **Effect:** DENY
- **Priority:** 100
- **Actors:** FullTimeEmployee, Contractor, EngineeringLead, Vendor
- **Actions:** DeployUnencrypted
- **Controls:** SOC2-CC6.7, HIPAA-164.312

## Section 2 — Data Export & External Access

### [SEC-2.1] Internal Analytics Export for Full-Time Staff
Full-time employees may export aggregated internal analytics datasets when anonymized and stored on managed devices.
- **Effect:** ALLOW
- **Priority:** 20
- **Actors:** FullTimeEmployee, EngineeringLead
- **Actions:** ExportCustomerPII
- **Requires:** AnonymizedDataOnly, ZeroTrustVPN
- **Controls:** SOC2-CC6.1

### [SEC-2.4] General Contractor Data Export Rule
Contractors may export customer analytics datasets for project deliverables after obtaining written approval from their direct engineering manager.
- **Effect:** ALLOW
- **Priority:** 15
- **Actors:** Contractor
- **Actions:** ExportCustomerPII
- **Requires:** ManagerApproval
- **Controls:** SOC2-CC6.2

### [SEC-2.5] Bulk Telemetry Sharing Prohibition
Raw production telemetry containing session tokens or user identifiers must never be shared with unvetted third parties.
- **Effect:** DENY
- **Priority:** 80
- **Actors:** FullTimeEmployee, Contractor, Vendor
- **Actions:** ShareTelemetryLogs
- **Controls:** SOC2-CC6.7, GDPR-Art32

## Section 5 — Third-Party & Vendor Boundaries

### [SEC-5.7] Prohibition on Persistent Vendor Database Access
External vendors are strictly prohibited from holding persistent direct credentials to production databases under any commercial SLA.
- **Effect:** DENY
- **Priority:** 70
- **Actors:** Vendor, Subprocessor
- **Actions:** AccessProdDB
- **Controls:** SOC2-CC6.3, ISO27001-A.5.19

### [SEC-5.8] Time-Boxed Vendor Break-Glass Access
During a declared Severity-1 outage, an EngineeringLead may grant a Vendor ephemeral 4-hour database access only if CISO approval is logged.
- **Effect:** ALLOW
- **Priority:** 85
- **Actors:** Vendor
- **Actions:** AccessProdDB
- **When:** EmergencyIncidentDeclared
- **Requires:** WrittenCISOApproval, ZeroTrustVPN
- **Overrides:** SEC-5.7 (Emergency break-glass exception supersedes standing vendor ban only while incident is active)
- **Controls:** SOC2-CC6.3

## Section 6 — Emergency Controls & AI Boundaries

### [SEC-6.1] Baseline MFA Enforcement Standard
No user account may disable MFA enforcement for convenience or automated scripting without formal compensating controls.
- **Effect:** DENY
- **Priority:** 90
- **Actors:** FullTimeEmployee, Contractor, EngineeringLead
- **Actions:** BypassMFA
- **Controls:** SOC2-CC6.1

### [SEC-7.2] Security Governance Over AI Prompt Retention
External AI model usage involving operational metadata is governed by privacy retention controls rather than general developer AI permissions.
- **Effect:** DENY
- **Priority:** 60
- **Actors:** FullTimeEmployee, Contractor, EngineeringLead
- **Actions:** UseExternalLLM
- **Overrides:** AI-3.1 (Security governance requires privacy retention verification before external LLM use)
- **Controls:** SOC2-CC6.7
