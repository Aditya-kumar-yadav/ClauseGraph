# Global Data Privacy & GDPR Addendum (Privacy Addendum v2.8)
- **Document ID:** `DOC-PRIVACY`
- **Domain:** Privacy
- **Version:** 2.8
- **Effective Date:** 2026-03-01

## Section 4 — Telemetry & AI Processing

### [PRIV-4.1] Anonymized Telemetry Exception for Diagnostics
Aggregated telemetry stripped of all direct and indirect identifiers may be shared with vetted observability partners.
- **Effect:** ALLOW
- **Priority:** 85
- **Actors:** FullTimeEmployee, Vendor
- **Actions:** ShareTelemetryLogs
- **Requires:** AnonymizedDataOnly, DPAExecuted
- **Overrides:** SEC-2.5 (Anonymized diagnostics with an executed DPA are permitted despite general raw telemetry ban)
- **Controls:** GDPR-Art32

### [PRIV-4.4] Privacy Deferral to Approved Enterprise AI Gateways
Where prompts pass through zero-retention enterprise gateways, AI usage rules defer back to the AI Tooling Policy for model selection.
- **Effect:** ALLOW
- **Priority:** 65
- **Actors:** FullTimeEmployee, EngineeringLead
- **Actions:** UseExternalLLM
- **When:** ZeroRetentionGateway
- **Overrides:** SEC-7.2 (Zero-retention enterprise gateways satisfy privacy retention rules and defer to AI-3.1)
- **Controls:** GDPR-Art28

## Section 9 — Cross-Border & Contractor PII Transfers

### [PRIV-9.1] Strict EU Customer PII Export Gate
For EU customer PII, manager approval alone is insufficient; contractors must obtain written CISO authorization and an executed Data Processing Agreement before any export.
- **Effect:** REQUIRE
- **Priority:** 90
- **Actors:** Contractor, FullTimeEmployee
- **Actions:** ExportCustomerPII
- **When:** RegionIsEU
- **Requires:** WrittenCISOApproval, DPAExecuted
- **Overrides:** SEC-2.4 (Privacy Addendum supersedes general contractor export permission whenever EU customer PII is involved)
- **Controls:** GDPR-Art28, GDPR-Art44

### [PRIV-9.3] Cross-Border Unmasked EU PII Block
Exporting unmasked EU customer PII outside the EEA is strictly prohibited unless full anonymization is verified prior to transfer.
- **Effect:** DENY
- **Priority:** 110
- **Actors:** Contractor, Vendor, Subprocessor
- **Actions:** ExportCustomerPII
- **When:** RegionIsEU
- **Unless:** AnonymizedDataOnly
- **Overrides:** PRIV-9.1 (Even with WrittenCISOApproval and DPA, unmasked cross-border EU PII export remains blocked unless anonymized)
- **Controls:** GDPR-Art44, GDPR-Art28

### [PRIV-9.5] Subprocessor Onboarding Gate
Vendors may not subcontract personal data processing to downstream subprocessors without prior written customer notice and an executed DPA.
- **Effect:** DENY
- **Priority:** 95
- **Actors:** Vendor, Subprocessor
- **Actions:** SubcontractProcessing
- **Requires:** DPAExecuted, WrittenCISOApproval
- **Controls:** GDPR-Art28
