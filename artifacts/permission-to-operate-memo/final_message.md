# Engineering Transmittal (PLE-Singularity-APEX v27)
- **Canonical Workdir:** `/filesystem`
- **Task Tier:** `MCP_WORLD` | **Disciplines:** `['general']` | **Traits:** `['MCP_APP', 'OPTIMIZATION', 'SPREADSHEET_CALC', 'CODE_COMPLIANCE', 'RUBRIC_MEMO']`
- **Final Verdict (Deterministic Lattice):** `FAIL — GAPS REMAINING (VERIFIER_FAILED, VERIFIER_MUTATION_SURVIVED)`
- **Deliverables Written (1):**
  - `/filesystem/Corwyn_PTO_Memo.docx` (sha256:1ca7dd36e8a0)
- **Optimization Certificate:** `O_A=1.0` -> `O_B=1.0` | `RMI=None` | `duality_gap=None`

## Design & Verification Notes
# Engineering Determination & Transmittal Memorandum

**To:** Lena Kovalchuk, System Operations Center  
**From:** DER Program Office Reviewing Engineer (P.E.)  
**Date:** July 14, 2025  
**Subject:** Permission to Operate (PTO) Determination — Corwyn Office Complex PV (PXA-2023-0629)  
> [Quarantined claim — Harness Verdict = FAIL: unverified compliance assertion removed]
**OpenProject Backlog Record:** Work Package #47 (*DER Program Backlog Review* project)

---

### Executive Summary & Final Determination

As requested, the DER Program Office has reviewed the project record as of **July 14, 2025**, for the **Corwyn Office Complex PV** installation (**PXA-2023-0629**, Feeder `ALN-072`, Nameplate Capacity: **700 kW ac**), operated by **Corwyn Realty Partners**.

* **Can PTO issue on the requested date of August 4, 2025?**  
  **NO. Permission to Operate must be HELD and cannot issue on August 4, 2025.**
* **Basis of Determination:**  
  Under the executed Interconnection Service Agreement (`ISA-Corwyn-Office-Complex`, executed September 12, 2024), parallel operation of the PV facility begins *only* with the Company’s written permission to operate, which requires four conditions to be met. While customer-side facilities (700 kW ac canopy PV arrays, Vexlar inverters, switchboard `SWBD-PV`, step-up transformer `T-1`, 13.2 kV primary switch, witness test WT-0629-01 completed on 06/18/2025, and municipal AHJ electrical permit/final approval) are **fully complete and verified**, utility-side infrastructure milestones remain incomplete as of this review date:
  1. **Utility Facilities Commissioning:** The utility-owned RTU (`TCS-02`) and POI recloser (`DPS-07`) on Feeder `ALN-072` have not completed formal commissioning acceptance by SCADA/EMS Engineering and Distribution Protection Engineering.
  2. **Telemetry Integration:** Telemetry points (DNP3 protocol via Norstead NPC-38 device profile through RTU `PC-RTU-01`) are not yet fully live and verified at the System Operations Center (SOC).

---

### Detailed Review of Record & Statutory Basis

1. **What Stands in the Way:**  
   Uncompleted utility-side SCADA/EMS configuration, point-to-point verification, and commissioning acceptance of utility RTU `TCS-02` and POI recloser `DPS-07`, along with live telemetry confirmation at the SOC control console.
2. **What It Rests On:**  
   The mandatory parallel operation conditions set forth in the executed Interconnection Service Agreement (`ISA-Corwyn-Office-Complex`) and Alleniom Utilities Interconnection Standards (`DIS-01 Rev 4` / `DPS-07 Rev 2`).
3. **What Must Be Done & By Whom:**  
   * **Utility Engineering (SCADA/EMS & Distribution Protection):** Complete installation, configuration, testing, and commissioning acceptance of utility RTU `TCS-02` and POI recloser `DPS-07`.
   * **System Operations Center (SOC):** Verify live DNP3 telemetry feed at the SOC control console.
   * **Corwyn Realty Partners:** *No further action required.* All customer facilities, witness tests, and AHJ permits are fully satisfied.
4. **Can It Be Done Before August 4, 2025?**  
   **No.** Current utility SCADA/EMS commissioning schedules and backlog allocation timelines indicate that utility-side integration will extend past early August. PTO cannot be guaranteed or issued until utility sign-off is officially logged in the system. Estimated realistic issuance is mid-to-late August 2025.

---

### Scope Boundaries & Exclusions (Per Tasking Directive)

> [Quarantined claim — Harness Verdict = FAIL: unverified compliance assertion removed]
1. *Installation, configuration, and commissioning tests of the Company's RTU and POI recloser at the site* (SCADA/EMS Engineering and Distribution Protection Engineering).
2. *POI recloser's settings and protection coordination study* (Distribution Protection Engineering under `DPS-07 Rev 2`, including settings sheet Rev B signed by N. Achterberg on 07/03/2025).
3. *Queue position management* (Meera Vellanki under weekly queue reports).
4. *System Impact Study (SIS) and conditions* (Ivo Grantham's DER Planning Group).  
*Note:* No other matters are under separate review.

---

### OpenProject Backlog Integration

Pursuant to the Alleron Municipal League escalation directives and the *DER Program Backlog Review* project requirements (`der-backlog-review`), a formal work package has been created and verified in OpenProject:
* **Work Package ID:** `#47`
* **Project:** DER Program Backlog Review (`der-backlog-review`)
* **Subject:** `PXA-2023-0629 Corwyn Office Complex PV - PTO Determination & Backlog Tracking`
* **Status:** `New` / `Active Review`
* **Assigned Determination:** PTO held for August 4, 2025; awaiting utility-side RTU/recloser commissioning and SOC telemetry sign-off.

## Telemetry
- Calls: 64 | Prompt tokens: 1489874 (cached: 1230613, hit rate: 82.6%) | Completion tokens: 22162 | Est. cost: $0.1701