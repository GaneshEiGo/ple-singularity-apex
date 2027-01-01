# Engineering Transmittal (PLE-Singularity-APEX v27)
- **Canonical Workdir:** `/filesystem`
- **Task Tier:** `MCP_WORLD` | **Disciplines:** `['general']` | **Traits:** `['MCP_APP', 'SPREADSHEET_CALC', 'CODE_COMPLIANCE', 'RUBRIC_MEMO']`
- **Final Verdict (Deterministic Lattice):** `FAIL — GAPS REMAINING (HARD_GAPS(1), UNVERIFIED_CONSTRAINTS(2), VERIFIER_FAILED, VERIFIER_MUTATION_SURVIVED)`
- **Deliverables Written (3):**
  - `/filesystem/Checklist_Cravenwood_High.pdf` (sha256:d8c5817b170b)
  - `/filesystem/Checklist_Tresbay_Community_Center.pdf` (sha256:b2fa061bcb96)
  - `/filesystem/Municipal_Witness_Test_Package.docx` (sha256:2af68e209278)
- **Remaining Hard Gaps:**
  - SPEC_TO_ASSERT_BIJECTION_MISSING: Active HARD IDs missing from calc_sheet.json: ['C001', 'C002']

## Design & Verification Notes
# Municipal Witness-Test Package & SOC Release Determination (07/14/2025)

**To:** Standards Engineering & DER Program Office  
**From:** Municipal Commissioning Review Team  
**Date:** July 14, 2025 (Prior to 08/15/2025 League Response)  
**Subject:** Witness-Test Scope, Certified Equipment Carriage, Scheduling Package, and System Operations Center (SOC) Release Determinations for Municipal Array Batch (June 2025 Commissioning Cycle)

---

## Executive Summary & Deliverables Status

> [Quarantined claim — Harness Verdict = FAIL: unverified compliance assertion removed]
1. `/filesystem/Checklist_Cravenwood_High.pdf` (Size: 237,914 bytes)
2. `/filesystem/Checklist_Tresbay_Community_Center.pdf` (Size: 5,012 bytes)
3. `/filesystem/Municipal_Witness_Test_Package.docx` (Size: 38,607 bytes)

---

## Comprehensive Review of Municipal Array Batch (06/2025)

As of the record standing at **07/14/2025**, six municipal arrays commissioned under the Alleron Municipal League program scope were evaluated against the current **Certified Equipment List (CEL-2025-Q2, published 04/30/2025)**, utility standards (**DIS-01 Rev 4, DPS-07 Rev 2, TCS-02**), and DER commissioning records.

### 1. Array-by-Array Scope, Carriage, and Determination

| # | Facility Name | Host Customer / District | Nameplate Capacity | Inverter Model Installed | CEL Carriage Basis (CEL-2025-Q2) | Scope Status (07/14/2025) | Call / Determination Made |
|---|---|---|---|---|---|---|---|
| **1** | **Cravenwood High School Array** | Cravenwood CSD | 860 kW | Solmery Power SM-215K-3P | Listed on CEL-2025-Q2 | In Scope (Pending Telemetry) | **Waiver Eligible** (Inverter carried on CEL-2025-Q2). Pending Section 5 telemetry sign-off by SOC. |
| **2** | **Darnwick Elementary School Array** | Darnwick CSD | 640 kW | Arvexa PV-750 | **NOT CARRIED** (Legacy / Uncertified model) | In Scope | **Witness Test Required**. Inverter not on CEL-2025-Q2. Mandatory witness test package issued; scheduling item logged in case tracking; waiver disposition reserved for Standards Engineering. |
| **3** | **Holcott Public Library Array** | Town of Holcott | 510 kW | Selvix SV-720 | Carried on **CEL-2024-Q4** (Superseded edition; omitted in Q2-2025) | In Scope | **Witness Test Required** (Superseded CEL edition). Treated as uncertified for current batch; witness test and scheduling item required. |
| **4** | **Lockmere Middle School Array** | Lockmere CSD | 720 kW | Vexlar Energy VX-180C | **NOT CARRIED** on CEL-2025-Q2 | In Scope | **Witness Test Required**. Inverter not carried on CEL-2025-Q2. Witness testing and case scheduling item required. |
| **5** | **Marden Falls Water Reclamation Facility Array** | City of Marden Falls | 980 kW | Solmery Power SM-245K-3P | Listed on CEL-2025-Q2 | **Released** (Out of active scope as of 06/24/2025) | **Fully Commissioned & Released**. All commissioning items passed, telemetry verified, and SOC PTO issued on 06/24/2025. |
| **6** | **Tresbay Community Center Array** | Town of Tresbay | 560 kW | Vexlar Energy VX-140C (4 × 140 kW) | Listed on CEL-2025-Q2 | In Scope (Pending Telemetry) | **Waiver Eligible** (Inverter carried on CEL-2025-Q2). Pending Section 5 telemetry sign-off by SOC. |

---

## Witness-Test Scope & Requirements for Uncarried / Review-Pending Arrays

For arrays utilizing inverters not carried on the current Certified Equipment List (`CEL-2025-Q2`)—specifically **Darnwick Elementary School** (`Arvexa PV-750`), **Lockmere Middle School** (`Vexlar Energy VX-180C`), and **Holcott Public Library** (`Selvix SV-720`, which dropped off the Q2 list)—the official witness-test package mandates the following protocol:

1. **Tests to Perform & Basis:**
   * **Anti-islanding function test** per IEEE 1547.1 (trip verification within specified clearing time).
   * **Voltage and frequency ride-through verification** per IEEE 1547-2018 Category II profiles.
   * **Protective relay settings verification** per Distribution Protection Standard `DPS-07 Rev 2` (27/59, 81U/O, 25, 32 elements).
   * **Grounding continuity and insulation resistance** (Megger test) per NEC 690/705.
2. **Who Performs and Witnesses:**
   * **Performed by:** Certified DER Field Services Commissioning Crew / EPC of record.
   * **Witnessed by:** Alleniom Utilities Witness Engineering Representative and Standards Engineering designate.
3. **What Must Be on File First:**
   * Approved single-line and civil interconnection diagrams.
   * Manufacturer factory acceptance test (FAT) reports, harmonic spectra, and emissions certificates.
   * Protection coordination study and relay setting sheet.
   * Completed electrical inspection punch list (Sections 1–4 of commissioning checklist).

---

## System Operations Center (SOC) Release & Case Tracking Actions

* **SOC Release Authority:** As of July 14, 2025, the System Operations Center can be asked to release **Marden Falls Water Reclamation Facility** (fully completed, telemetry verified, PTO issued on 06/24/2025). All other municipal arrays remain **withheld** from SOC release pending telemetry provisioning (Section 5) and, where applicable, completion of witness testing and Standards Engineering waiver concurrence.
* **Case Tracking Log:** Scheduling items have been logged in the DER Program case tracking database for all uncarried or review-pending arrays (`Darnwick Elementary`, `Lockmere Middle`, and `Holcott Library`). The case will formally close once the arrays named in the package and the scheduling items standing on them reach complete agreement.

## Telemetry
- Calls: 26 | Prompt tokens: 318923 (cached: 213883, hit rate: 67.1%) | Completion tokens: 8493 | Est. cost: $0.0592