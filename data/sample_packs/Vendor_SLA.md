# Enterprise Vendor Master Services & SLA (Vendor SLA v3.1)
- **Document ID:** `DOC-VENDORSLA`
- **Domain:** Procurement & Legal
- **Version:** 3.1
- **Effective Date:** 2026-02-10

## Section 4 — Support & Production Diagnostics

### [SLA-4.1] Managed Support Ticket Triage Access
Certified vendor support engineers may inspect anonymized diagnostic bundles uploaded to the secure support portal.
- **Effect:** ALLOW
- **Priority:** 30
- **Actors:** Vendor
- **Actions:** ShareTelemetryLogs
- **Requires:** AnonymizedDataOnly, SOC2TypeIIValid
- **Controls:** SOC2-CC6.3

### [SLA-4.2] Persistent Vendor Production Diagnostic Access
Approved Tier-1 Vendors with a valid SOC2 Type II report may maintain persistent read-only production database credentials for 90-day root-cause SLA diagnostics.
- **Effect:** ALLOW
- **Priority:** 70
- **Actors:** Vendor
- **Actions:** AccessProdDB
- **Requires:** SOC2TypeIIValid
- **Controls:** SOC2-CC6.3

### [SLA-4.5] Permitted Subcontracting Under Pre-Approved List
Tier-1 Vendors may engage pre-approved cloud infrastructure subprocessors listed in Schedule C without separate consent per ticket.
- **Effect:** ALLOW
- **Priority:** 60
- **Actors:** Vendor, Subprocessor
- **Actions:** SubcontractProcessing
- **Requires:** SOC2TypeIIValid
- **Controls:** SOC2-CC6.3

### [SLA-4.8] Legacy Unencrypted Staging Allowance
Legacy vendor connectors deployed prior to 2024 may operate over private VPC peering without application-layer TLS until migration completes.
- **Effect:** ALLOW
- **Priority:** 40
- **Actors:** Vendor
- **Actions:** DeployUnencrypted
- **Requires:** ZeroTrustVPN
- **Controls:** ISO27001-A.8.24
