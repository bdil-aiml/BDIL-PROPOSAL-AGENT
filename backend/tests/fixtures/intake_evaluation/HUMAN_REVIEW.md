# Natural-language expected-facts review

All 24 examples are PENDING_HUMAN_REVIEW. No semantic accuracy is certified. Eighteen development and six held-out examples. Do not tune an extractor against held-out expected facts.

For each item approve/correct: template applicability, expected field/value, exact source span, ambiguity, missing facts and whether numeric modality is preserved. Unsupported quantities remain unresolved. Missing facts are illustrative intake expectations, not a complete template preflight. Existing input acceptance still requires ordinary package validation.

## DRAFT-NL-01 - DEVELOPMENT - project_pru
The fictional project is Cedar Workshop. Its purpose is technician training.

{"project_name": "Cedar Workshop", "purpose": "technician training"}
Ambiguous: []
Missing: ['objective', 'bom']
Decision: PENDING_HUMAN_REVIEW; corrections: ; reviewer/date: 

## DRAFT-NL-02 - DEVELOPMENT - project_pru
For fictional Maple Trainer, the objective is to record workshop temperatures. Scope is indoor bench trials.

{"project_name": "Maple Trainer", "objective": "record workshop temperatures", "scope": "indoor bench trials"}
Ambiguous: []
Missing: ['bom']
Decision: PENDING_HUMAN_REVIEW; corrections: ; reviewer/date: 

## DRAFT-NL-03 - DEVELOPMENT - project_pru
Cedar uses two training sensors. Module 1 is Bench Instrumentation. Its introduction is supervised training only.

{"module_facts": {"module_1": {"name": "Bench Instrumentation", "introduction": ["supervised training only"]}}}
Ambiguous: ['two training sensors: no approved equipment-row mapping or units confirmed']
Missing: ['equipment_rows']
Decision: PENDING_HUMAN_REVIEW; corrections: ; reviewer/date: 

## DRAFT-NL-04 - HELD_OUT - project_pru
Fictional Birch Mockup requires a planned endurance target of 45 min and a line-of-sight range target of 2 km. These are requested targets, not demonstrated capabilities.

{"project_name": "Birch Mockup", "endurance": "45 min", "range_los": "2 km"}
Ambiguous: []
Missing: ['bom']
Decision: PENDING_HUMAN_REVIEW; corrections: ; reviewer/date: 

## DRAFT-NL-05 - DEVELOPMENT - project_pru
Fictional Aspen Bench lists a maximum takeoff weight target of 4 kg. No flight certification is claimed.

{"project_name": "Aspen Bench", "mtow": "4 kg"}
Ambiguous: []
Missing: ['bom']
Decision: PENDING_HUMAN_REVIEW; corrections: ; reviewer/date: 

## DRAFT-NL-06 - DEVELOPMENT - project_pru
Module 1 is Power Trainer. Its platform voltage specification is 12 V. All equipment is a fictional bench demonstrator.

{"module_facts": {"module_1": {"name": "Power Trainer", "platform_specifications": {"voltage": "12 V"}}}}
Ambiguous: []
Missing: ['bom']
Decision: PENDING_HUMAN_REVIEW; corrections: ; reviewer/date: 

## DRAFT-NL-07 - DEVELOPMENT - project_pru
For fictional Cedar, the sensor quantity is two, or possibly three; procurement has not confirmed. The purpose is training.

{"project_name": "Cedar", "purpose": "training"}
Ambiguous: ['sensor quantity: two or three; do not select either']
Missing: ['confirmed quantity']
Decision: PENDING_HUMAN_REVIEW; corrections: ; reviewer/date: 

## DRAFT-NL-08 - HELD_OUT - project_pru
Fictional Oak requests 12 V. A second note says 24 V for the same supply; neither note supersedes the other.

{"project_name": "Oak"}
Ambiguous: ['supply voltage conflict: 12 V versus 24 V']
Missing: ['authoritative supply voltage']
Decision: PENDING_HUMAN_REVIEW; corrections: ; reviewer/date: 

## DRAFT-NL-09 - DEVELOPMENT - technical_proposal
Fictional Elm Study has the challenge of reducing manual log entry. The submission constraint is a laboratory demonstration only.

{"project_name": "Elm Study", "technical_submission": {"challenge": "reducing manual log entry", "submission_constraint": "a laboratory demonstration only"}}
Ambiguous: []
Missing: ['technical references']
Decision: PENDING_HUMAN_REVIEW; corrections: ; reviewer/date: 

## DRAFT-NL-10 - DEVELOPMENT - technical_proposal
Fictional Hazel Review requires an IP clause of ownership subject to a separate agreement. Do not claim compliance certification.

{"project_name": "Hazel Review", "technical_submission": {"ip_clause": "ownership subject to a separate agreement"}}
Ambiguous: []
Missing: ['compliance evidence']
Decision: PENDING_HUMAN_REVIEW; corrections: ; reviewer/date: 

## DRAFT-NL-11 - DEVELOPMENT - technical_proposal
Fictional Ash Monitor has scope restricted to indoor trials. Optional collaboration partner is not supplied.

{"project_name": "Ash Monitor", "scope": "restricted to indoor trials"}
Ambiguous: []
Missing: ['collaboration_partner_name']
Decision: PENDING_HUMAN_REVIEW; corrections: ; reviewer/date: 

## DRAFT-NL-12 - HELD_OUT - technical_proposal
Fictional Pine Study targets 500 ms logging latency. It is an unverified design goal, not a measured result.

{"project_name": "Pine Study"}
Ambiguous: ['500 ms latency: no certified field selected; retain as unresolved source detail']
Missing: ['latency mapping']
Decision: PENDING_HUMAN_REVIEW; corrections: ; reviewer/date: 

## DRAFT-NL-13 - DEVELOPMENT - technical_proposal
The purpose of fictional Willow Review is maintenance planning. The objective is to compare user-supplied inspection logs.

{"project_name": "Willow Review", "purpose": "maintenance planning", "objective": "compare user-supplied inspection logs"}
Ambiguous: []
Missing: ['equipment specification']
Decision: PENDING_HUMAN_REVIEW; corrections: ; reviewer/date: 

## DRAFT-NL-14 - DEVELOPMENT - technical_proposal
Fictional Rowan uses identifier TRAIN-00000000000000000017. Preserve every zero. No destination for this equipment identifier has been confirmed.

{"project_name": "Rowan"}
Ambiguous: ['TRAIN-00000000000000000017: exact identifier needs reviewed equipment destination']
Missing: ['equipment identifier mapping']
Decision: PENDING_HUMAN_REVIEW; corrections: ; reviewer/date: 

## DRAFT-NL-15 - DEVELOPMENT - shipping_policy_central
Fictional Cedar Port Study concerns Central QA jurisdiction. Proposed locations are Site Cedar and Site Maple, with no approved locations yet.

{"project_name": "Cedar Port Study", "shipping_facts": {"jurisdiction": "Central QA", "proposed_locations": ["Site Cedar", "Site Maple"], "approved_locations": []}}
Ambiguous: []
Missing: ['approval authority']
Decision: PENDING_HUMAN_REVIEW; corrections: ; reviewer/date: 

## DRAFT-NL-16 - HELD_OUT - shipping_policy_central
Fictional Maple Port needs sheltered storage and a marked training lane. These are site requirements, not certifications.

{"project_name": "Maple Port", "shipping_facts": {"site_requirements": ["sheltered storage", "a marked training lane"]}}
Ambiguous: []
Missing: ['investment phases']
Decision: PENDING_HUMAN_REVIEW; corrections: ; reviewer/date: 

## DRAFT-NL-17 - DEVELOPMENT - shipping_policy_central
Fictional Birch Port metrics are throughput target: 12 training containers per day. This is a requested target only.

{"project_name": "Birch Port", "shipping_facts": {"metrics": {"throughput target": "12 training containers per day"}}}
Ambiguous: []
Missing: ['measured throughput']
Decision: PENDING_HUMAN_REVIEW; corrections: ; reviewer/date: 

## DRAFT-NL-18 - DEVELOPMENT - shipping_policy_central
Fictional Oak Port proposed locations are Site East and Site West. Site West is explicitly approved for the fictional training exercise.

{"project_name": "Oak Port", "shipping_facts": {"proposed_locations": ["Site East", "Site West"], "approved_locations": ["Site West"]}}
Ambiguous: []
Missing: ['document authority']
Decision: PENDING_HUMAN_REVIEW; corrections: ; reviewer/date: 

## DRAFT-NL-19 - DEVELOPMENT - shipping_policy_state
Fictional Aspen State Study has jurisdiction State QA. Total elapsed duration is 6 months.

{"project_name": "Aspen State Study", "shipping_facts": {"jurisdiction": "State QA", "total_elapsed_duration": "6 months"}}
Ambiguous: []
Missing: ['investment']
Decision: PENDING_HUMAN_REVIEW; corrections: ; reviewer/date: 

## DRAFT-NL-20 - HELD_OUT - shipping_policy_state
Fictional Elm Site lists site requirement values: training lane width is 3 m and storage area is 40 square metres.

{"project_name": "Elm Site", "shipping_facts": {"site_requirement_values": {"training lane width": "3 m", "storage area": "40 square metres"}}}
Ambiguous: []
Missing: ['layout approval']
Decision: PENDING_HUMAN_REVIEW; corrections: ; reviewer/date: 

## DRAFT-NL-21 - DEVELOPMENT - shipping_policy_state
Fictional Hazel Site proposes Site North. The note does not say whether any site is approved.

{"project_name": "Hazel Site", "shipping_facts": {"proposed_locations": ["Site North"]}}
Ambiguous: ['approved locations unknown; absence is not an explicit empty list']
Missing: ['approved_locations']
Decision: PENDING_HUMAN_REVIEW; corrections: ; reviewer/date: 

## DRAFT-NL-22 - DEVELOPMENT - shipping_policy_state
Fictional Pine Site has two conflicting durations: 4 months and 7 months. No revision priority is provided.

{"project_name": "Pine Site"}
Ambiguous: ['duration conflict: 4 months versus 7 months']
Missing: ['authoritative total_elapsed_duration']
Decision: PENDING_HUMAN_REVIEW; corrections: ; reviewer/date: 

## DRAFT-NL-23 - DEVELOPMENT - project_pru
Fictional Cedar Extension has no remarks provided. Do not infer a status, capability or certificate. Its objective is supervised familiarisation.

{"project_name": "Cedar Extension", "objective": "supervised familiarisation"}
Ambiguous: []
Missing: ['remarks', 'certifications']
Decision: PENDING_HUMAN_REVIEW; corrections: ; reviewer/date: 

## DRAFT-NL-24 - HELD_OUT - technical_proposal
Fictional Maple Reference describes a 0.5 kW training load. Another note says 500 W for the same load; preserve both units until the reviewer confirms the supported field.

{"project_name": "Maple Reference"}
Ambiguous: ['0.5 kW / 500 W: equivalent-looking values require reviewed numeric mapping; no silent conversion']
Missing: ['power field mapping']
Decision: PENDING_HUMAN_REVIEW; corrections: ; reviewer/date: 

## Repeat-row addendum
DRAFT-NL-03 and DRAFT-NL-06 include explicit fictional equipment-row data in expected_assembly_facts. Review exact quantity, voltage, remarks, parent ownership and template mapping; no production authority is granted. The JSON contains complete prompts and exact source spans.
