### Job-Readiness-Journey-_-BRD_-Technical-Design-_-Build-Pack.pdf (PDF, converted to Markdown)
## Page 1

Job Readiness Journey – BRD, Technical 
Design & Build Pack
PluginLive Technologies Pvt. Ltd. | Version 1.0 (Draft) | 27 Nov 2026 | Owner: Prakash
Chinnadurai, Co-Founder & CTO
Contents: Part A – Business Requirements (BRD) · Part B – Technical Design · Part C – ER
Diagram · Part D – Wireframes · Part E – Sample Graphs & Reports · Part F – Claude Code /
Codex Prompts · Part G – Delivery Plan
PART A – BUSINESS REQUIREMENTS 
DOCUMENT (BRD)
1. Purpose
Build an automated, data-driven Job Readiness Journey that takes every candidate from
a baseline psychometric profile to a verified "Role Fit / Job Ready" status. The system
routes each candidate through assessments, AI interviews and targeted learning loops,
shows how far they are from being job ready, and finally matches them with live jobs from
LinkedIn, Naukri and other portals. The orchestration runs on n8n AI workflows.
2. Business Objectives
# Objective Measure
O1 Standardise a single readiness pathway for
all candidates
100% of candidates enter via
psychometric
O2 Replace generic learning with score-driven,
role-specific learning
% of learning hours mapped to a skill
gap
O3 Reduce time from onboarding to job-ready Median days to Role Fit
O4 Give candidates, TPOs and recruiters a clear
"distance to job ready"
Readiness Index coverage = 100%
O5 Convert readiness into placements Job click-through and application rate
Job Readiness Journey – BRD, Technical Design & Build Pack
Page 1 of 39

## Page 2

3. Scope
In scope: psychometric assessment; role recommendation; 2 JD-based assessments;
threshold engine; learning recommendation (30–60 h and 60–80 h tracks); 2 AI interviews;
loop/retry management; BI analytics; AI job search and link delivery; notifications; admin
configuration; audit trail.
Out of scope (v1): building the learning content itself (existing LMS/content is mapped),
recruiter-side ATS, payments, direct auto-apply on portals.
4. Stakeholders & Personas
Persona Needs
Candidate / Student Clear next step, score feedback, learning plan, job
links
TPO / Institution admin Cohort readiness, at-risk candidates, drill-down by
branch/batch
Corporate / Recruiter List of Role-Fit certified candidates
PluginLive Ops / Admin Configure thresholds, roles, JD assessments,
portals
Mentor / Coach (optional) Intervene for repeat-failure candidates
Job Readiness Journey – BRD, Technical Design & Build Pack
Page 2 of 39

## Page 3

5. Journey Overview
[Onboard] -> [1. Psychometric] -> [Role Recommendation (Top 3, candidate 
picks 1)]
     -> [2. JD Assessment 1 + JD Assessment 2] -> Avg JD Score
           |-- Avg < 90 --> [Learning Track A: 30-60 hrs] --> re-take JD 
assessments (loop)
           |-- Avg >= 90 --> [3. AI Interview 1 + AI Interview 2] -> Avg 
Interview Score
                     |-- Avg >= 85 --> [ROLE FIT / JOB READY] --> [AI Job 
Search -> Job Links]
                     |-- Avg < 85  --> [Learning Track B: AI learning 60-80 
hrs] --> re-take (loop)
[BI Analytics at every stage: scores, gaps, recommended approach, distance to 
job-ready]
6. Business Rules
ID Rule
BR-01 Psychometric assessment is mandatory and is the
first gate. No other assessment unlocks before it is
complete.
BR-02 Role recommendation is generated from
psychometric results (Top 3 roles with fit %).
Candidate confirms one target role (admin may
allow a secondary role).
BR-03 Each target role has exactly 2 JD-based
assessments (JD-A1, JD-A2) mapped to that role's
JD.
BR-04 JD Average = (JD-A1 + JD-A2) / 2.
BR-05 If JD Average < 90 → system recommends role-
specific learning of 30–60 hours, sized by gap (see
7.2).
BR-06 If JD Average >= 90 → candidate unlocks AI
Interview (2 interviews).
Job Readiness Journey – BRD, Technical Design & Build Pack
Page 3 of 39

## Page 4

Assumptions for ambiguous points in the request (please confirm): (a) score
exactly 90 passes the JD gate and exactly 85 passes the interview gate; (b) "AI
interview 9 (Average 2 interview)" means the average of two AI interviews; (c) the
JD-assessment retry after learning repeats both JD assessments with fresh
questions; (d) scores are on a 0–100 scale.
ID Rule
BR-07 Interview Average = (AI-I1 + AI-I2) / 2.
BR-08 If Interview Average >= 85 → status = Role Fit (Job
Ready); journey closes for that role and job
recommendation starts.
BR-09 If Interview Average < 85 → system recommends AI
learning of 60–80 hours (interview-skill and role-
depth focus) and the cycle repeats.
BR-10 After completing the assigned learning (>= 80% of
hours/modules and mini-quiz pass), candidate re-
takes the relevant stage. Cycle continues until
thresholds are cleared.
BR-11 Every retry uses a different question set /
interview scenario (no repeat of the same items).
BR-12 Minimum cool-off between attempts is
configurable (default 7 days or learning
completion, whichever is later).
BR-13 After 3 failed cycles at the same stage, flag
candidate for mentor intervention.
BR-14 All thresholds (90, 85), hour bands, cool-off and
attempt limits are admin-configurable per role, not
hard-coded.
BR-15 Job links are only sent to candidates with Role Fit
status (configurable: allow "Almost Ready"
candidates to receive stretch jobs).
Job Readiness Journey – BRD, Technical Design & Build Pack
Page 4 of 39

## Page 5

7. Functional Requirements
7.1 Psychometric & Role Recommendation
7.2 JD-Based Assessments & Learning Track A (30–60 h)
ID Requirement Priority
FR-01 Candidate completes psychometric assessment
(personality, aptitude, interests, work-style; ~45
min, resumable).
Must
FR-02 System computes trait scores and maps to a role-
fit matrix (role master with trait weights).
Must
FR-03 AI generates Top 3 role recommendations with fit
%, rationale and strengths.
Must
FR-04 Candidate selects target role; selection is logged
and changeable by admin only after a reason is
recorded.
Must
FR-05 Psychometric validity: timers, one-attempt-per-90-
days, consistency checks.
Should
ID Requirement Priority
FR-06 Assign two JD-based assessments for the chosen
role (domain/technical + applied/case; skill-tagged
questions).
Must
FR-07 Compute skill-wise and overall score; compute JD
Average per BR-04.
Must
FR-08 If JD Average < 90, auto-generate learning plan:
modules mapped to weakest skills. Hours =
clamp(30 + (90 − JD Avg) × 1.0, 30, 60), e.g. avg 85
→ 35 h, avg 60 → 60 h.
Must
FR-09 Learning plan shows modules, hours, order, due
dates and weekly cadence; tracks progress.
Must
Job Readiness Journey – BRD, Technical Design & Build Pack
Page 5 of 39

## Page 6

7.3 AI Interview & Learning Track B (60–80 h)
7.4 BI Analytics (cross-cutting)
ID Requirement Priority
FR-10 On completion, unlock JD re-assessment with
fresh question set.
Must
ID Requirement Priority
FR-11 Unlock 2 AI interviews when JD Average >= 90
(video/voice/text; role-specific question
generation from the JD).
Must
FR-12 AI scores each interview on rubric: Role
knowledge, Problem solving, Communication,
Confidence/Presence, Structure (STAR),
Culture/Behavioural fit. Weighted to 0–100.
Must
FR-13 Interview Average computed per BR-07; transcript,
recording and rubric-level evidence stored.
Must
FR-14 If Interview Average >= 85 → mark Role Fit;
generate Job Readiness Certificate/summary.
Must
FR-15 If < 85 → generate AI learning plan of 60–80 h:
Hours = clamp(60 + (85 − Interview Avg) × 0.8, 60,
80); includes mock interviews, communication labs
and role deep-dives.
Must
FR-16 After learning, candidate repeats the interviews
(fresh scenarios); loop per BR-10.
Must
FR-17 Human review override for disputed AI scores
(admin/mentor), with audit.
Should
ID Requirement Priority
FR-18 Score analytics: psychometric traits, JD scores
(skill-wise), interview rubric scores, attempt-wise
trend.
Must
Job Readiness Journey – BRD, Technical Design & Build Pack
Page 6 of 39

## Page 7

7.5 Job Recommendation
ID Requirement Priority
FR-19 Recommended approach: AI narrative per
candidate: strengths, gaps, what to do next,
expected hours, expected readiness date.
Must
FR-20 Job-Ready Distance: Readiness Index (0–100) and
"gap to job ready" in points and estimated learning
hours/days.
Must
FR-21 Candidate dashboard, TPO/cohort dashboard,
admin funnel dashboard (see Part E).
Must
FR-22 Export (PDF/Excel), scheduled weekly email
report, filters by institution, batch, branch, role.
Should
ID Requirement Priority
FR-23 For Role-Fit candidates, AI search fetches live jobs
from LinkedIn, Naukri, Indeed, Foundit, company
career pages and PluginLive's own jobs (via
licensed APIs/partner feeds/aggregators; no
unauthorised scraping).
Must
FR-24 Match jobs to candidate role, skills, location,
expectations, experience; rank by Match Score
using embeddings + rules.
Must
FR-25 Send top N (default 10) job links via
email/WhatsApp/in-app, with match reasons;
refresh weekly; de-duplicate across portals.
Must
FR-26 Track link sent / opened / clicked / applied (self-
declared) for analytics.
Should
FR-27 Candidate feedback (relevant / not relevant) feeds
the ranking model.
Could
Job Readiness Journey – BRD, Technical Design & Build Pack
Page 7 of 39

## Page 8

7.6 Admin & Platform
8. Candidate State Model
ID Requirement Priority
FR-28 Admin console to manage roles, role-trait weights,
JD assessments, question banks, thresholds, hour
bands, learning catalogue mapping, portals.
Must
FR-29 Notifications (email, WhatsApp, in-app) at every
state change, nudges for stalled candidates.
Must
FR-30 Role-based access control, audit log of every score
and state transition.
Must
State Entry Exit
REGISTERED Onboarded Psychometric started
PSYCHOMETRIC_DONE Psychometric submitted Role selected
ROLE_SELECTED Role confirmed JD assessments assigned
JD_ASSESSMENT A1 and A2 scheduled Both scored
LEARNING_A JD Avg < 90 Learning complete
INTERVIEW_READY JD Avg >= 90 Interviews assigned
AI_INTERVIEW I1 and I2 in progress Both scored
LEARNING_B Interview Avg < 85 Learning complete
ROLE_FIT Interview Avg >= 85 Terminal (per role)
JOB_MATCHING Role Fit reached Placed / opted out
MENTOR_FLAG 3 failed cycles Mentor releases
Job Readiness Journey – BRD, Technical Design & Build Pack
Page 8 of 39

## Page 9

9. Readiness Index (Job-Ready Distance)
Readiness Index (RI) = 15% Psychometric Fit + 45% JD Average + 40% Interview
Average (interview component is 0 until interviews are taken; weights configurable).
Distance to job ready = max(0, 90 − RI) points, translated to hours using historical
learning-gain rate (default: 1 point per 1.5 learning hours; recalibrated from data).
10. Non-Functional Requirements
RI band Label Meaning
90–100 Job Ready Role Fit confirmed
75–89 Almost Ready Close; short targeted learning
55–74 Developing Structured learning needed
< 55 Foundation Long learning track; mentor support
Area Requirement
Scale 50,000 concurrent-capable candidates; 5,000
simultaneous assessment sessions
Performance Score computation < 5 s; dashboard load < 3 s; AI
interview feedback < 2 min after submit
Availability 99.5%
Security Encryption in transit/at rest, RBAC, PII masking in
BI, consent for recordings, data retention policy,
DPDP Act 2023 compliance
AI governance Rubric transparency, bias testing across
gender/region/college tier, human override,
model/prompt version logging
Auditability Immutable event log for every decision with
thresholds used
Integrations LMS, assessment engine, AI interview engine,
WhatsApp (e.g. Meta Cloud API), email, job portals
Job Readiness Journey – BRD, Technical Design & Build Pack
Page 9 of 39

## Page 10

11. KPIs
12. Risks & Mitigations
Area Requirement
Localisation English first; Hindi/Marathi/Tamil UI as phase 2
KPI Target (indicative)
Psychometric completion rate > 90%
JD pass rate at first attempt 25–35%
Avg cycles to Role Fit <= 2.0
Learning completion rate > 70%
Median days to Role Fit <= 45
Job link CTR > 25%
Role-Fit to interview-shortlist conversion > 30%
Risk Mitigation
Job portal terms restrict scraping Use official/partner APIs, licensed aggregators
(e.g. job-data APIs), RSS/

_(truncated — 44680 more characters)_