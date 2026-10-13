# Mock Miser — Proposed Solution Architecture

This document proposes the architecture for turning **Miser CORE (FIS Affinity Edge / DMSII)**
data changes into **near-real-time, CloudEvents-compliant events**, and explains the
reasoning behind each choice. It covers the POC architecture (what this repo demonstrates),
the target production architecture, the **hosting decision (Unisys-adjacent vs. Azure)**,
security, operations, and what is still undecided.

It is written to be read by both engineers and non-technical stakeholders: every diagram is
followed by a plain-English explanation, and every recommendation states its rationale and
its trade-offs. Diagrams use [Mermaid](https://mermaid.js.org/) and render in GitHub, VS
Code, and most Markdown viewers.

**Related documents**
- [README.md](../README.md) — plain-English overview and how to run the mock.
- [POC_ENHANCEMENTS.md](POC_ENHANCEMENTS.md) — glossary, each enhancement, risks, and status.
- [DESIGN.md](DESIGN.md) — the core mock's design and open questions (with current status).
- [DMSII_SPEC.md](DMSII_SPEC.md) — the binary format specification (verified vs. decided).

---

## 1. The problem in one picture

```mermaid
flowchart LR
    subgraph today["Today"]
        M1["Miser CORE<br/>(Unisys mainframe, DMSII)"]
        L1["Legacy on-prem<br/>integration solution"]
        C1["Downstream systems"]
        M1 --> L1 --> C1
    end
```

**Plain English.** Customer data lives inside a mainframe. Other systems get it through a
legacy on-premises integration solution. The SOW asks: *can we instead publish an
event every time data changes, so cloud, analytics, AI/ML, and digital-banking systems can
react in near real time — and so the legacy integration layer can eventually be retired?*

```mermaid
flowchart LR
    subgraph target["Target"]
        M2["Miser CORE<br/>(unchanged)"]
        A2["DMSII audit trail<br/>(already produced)"]
        X2["Change extractor<br/>(new)"]
        B2["Event backbone<br/>(Kafka / cloud eventing)"]
        C2["Consumers:<br/>cloud DB, analytics,<br/>AI/ML, digital banking,<br/>third parties"]
        M2 --> A2 --> X2 --> B2 --> C2
    end
```

**Key insight.** For an *audited* DMSII database (the DASDL `AUDIT` option, standard for a
banking core), Miser already writes a complete, ordered log of every committed change — the
**audit trail**, containing before and after images of each changed record. We do not need
to modify Miser. We read what it already produces and translate it. This is the least
invasive way to get change events out of a mainframe, and it is the same source the
commercial DMSII replication tool Rocket Databridge reads (its documentation states the
audit trail "contains before and after images for all changed records").

**Scope decision.** This project reads the audit logs **directly with a custom extractor**.
It does **not** use Databridge or Data Exchange. Those products are referenced only as
(a) documentation sources for the DMSII format and (b) alternatives considered — see §3.3.

---

## 2. What the POC (this repo) demonstrates

The mock stands in for the two halves we cannot develop against directly.

```mermaid
flowchart LR
    subgraph core["core/  (stands in for Miser CORE)"]
        UI["Web UI / synthetic generator"]
        ST["Store"]
        DF["DMSII-style binary<br/>data files"]
        AW["AuditWriter"]
        AF["MISER_AUDIT_NNNN<br/>audit files"]
        UI --> ST --> DF
        ST --> AW --> AF
    end

    subgraph ds["datastream/  (stands in for the extractor)"]
        RD["AuditReader<br/>(block-safe, cursor)"]
        AS["TransactionAssembler<br/>(group before/after by txn)"]
        DC["Decoder<br/>(binary -> fields)"]
        IV["Integrity<br/>(checksums, validation)"]
        DD["Dedupe<br/>(skip published ids)"]
        FM["Formatter<br/>(native | CloudEvents)"]
        RD --> AS --> DC --> IV --> DD --> FM
    end

    AF -->|"tail completed<br/>5,400-byte blocks"| RD
    FM --> EV["events.jsonl / stdout<br/>(-> Kafka in production)"]
```

**Plain English.** The left half fakes the bank system: it stores records in the same
binary style as DMSII and writes a realistic audit log. The right half is the extractor we
are actually prototyping: it reads the audit log, rebuilds each change, checks it, makes
sure it is not a duplicate, and emits a standards-based event.

### 2.1 Event processing sequence (one change)

```mermaid
sequenceDiagram
    participant Core as Miser CORE (mock)
    participant Audit as Audit trail
    participant Ext as Extractor (datastream)
    participant Dedupe as Dedupe store
    participant Sink as Event sink

    Core->>Audit: BTR (begin txn)
    Core->>Audit: BIO (before image) / DSM (after image)
    Core->>Audit: ETR (end txn)
    Core->>Audit: QP (quiet point) -> block flushed
    Ext->>Audit: read completed block
    Ext->>Ext: group images by transaction, decode fields
    Ext->>Ext: seal (checksums) + validate structure
    Ext->>Dedupe: seen(event id)?
    Dedupe-->>Ext: no
    Ext->>Sink: publish event (native or CloudEvents)
    Ext->>Dedupe: add(event id)
    Ext->>Ext: save cursor (bookmark)
```

**Why this order matters.** The event is published and recorded as *sent* **before** the
bookmark moves. If the extractor crashes at any point, on restart it re-reads from the old
bookmark, finds the ids already recorded, and skips them. The one remaining window is a
crash *after* publishing but *before* recording the id: that single event is sent again on
restart, with the same `event_id`. So delivery is **at-least-once with duplicates confined
to that window**; consumers dedupe on `event_id` to make it effectively-once. True
exactly-once would need the publish and the id record to commit together (e.g. Kafka
transactions).

### 2.2 What the POC proves — and what it cannot

| Proves | Cannot prove (needs real system access) |
|--------|------------------------------------------|
| Audit-log changes can be reconstructed into correct CREATE / MODIFY / DELETE events, verified field-by-field | Byte-exact compatibility with the **real** Miser audit format (the mock's layout is an educated guess) |
| Events can be emitted in **CloudEvents 1.0** | The real transaction-correlation key used by DMSII (mock uses an opt-in per-record tag) |
| Restart-safe, duplicate-free delivery | Real-world throughput, latency, and operational behavior at production volume |
| Concurrent (interleaved) transactions can be correlated correctly when a transaction key is available | The exact CFM record order/offsets and which fields are PII at this site (the CFM field *catalog* is documented — see DMSII_SPEC §5.1) |
| The extractor can adapt to a different audit layout via configuration | |
| The audit **envelope can be recovered from sample files without a spec**: `envelope_inference.py` blindly finds record boundaries, the header's extent and each header position's behaviour/encoding (proven on the mock's files and on a different synthetic layout) | That any inferred header field *means* what we think (e.g. that a 5-valued enumeration is the record type) — a DBA or format spec must confirm |

---

## 3. Recommended production architecture

```mermaid
flowchart TB
    subgraph mf["Unisys ClearPath MCP (on-prem)"]
        MISER["Miser CORE<br/>DMSII database"]
        AUDIT["DMSII audit trail<br/>MISER AUDIT nnnn"]
        MISER --> AUDIT
    end

    subgraph edge["Extraction tier (near the mainframe)"]
        ACC["Audit access<br/>(read-only mounted share / file transfer)"]
        CAP["1. Capture<br/>copy complete blocks"]
        DEC["2. Decode<br/>split records, decode,<br/>tokenize"]
        STI["3. Stitch + publish<br/>build event at ETR,<br/>CloudEvents, outbox"]
        LS[("Landing store<br/>raw blocks, decoded records,<br/>outbox, stage cursors")]
        ACC --> CAP
        CAP --> LS
        LS --> DEC --> LS
        LS --> STI --> LS
    end

    subgraph bus["Event backbone"]
        KAFKA["Kafka topic(s)<br/>e.g. miser.cfm.changes<br/>partition key = member_nbr"]
        REG["Schema registry<br/>(event schema versions)"]
        DLQ["Dead-letter / quarantine topic"]
    end

    subgraph consumers["Consumers"]
        CS["Current-state store<br/>(e.g. Postgres / cloud DB)"]
        AN["Analytics / lakehouse"]
        ML["AI / ML"]
        DB["Digital banking"]
        TP["Third-party integrations"]
    end

    subgraph gov["Cross-cutting"]
        SEC["Tokenization / masking<br/>RBAC, encryption"]
        OBS["Metrics, lag, alerts,<br/>audit logging"]
    end

    AUDIT --> ACC
    STI --> KAFKA
    STI -.-> DLQ
    KAFKA --> REG
    KAFKA --> CS
    KAFKA --> AN
    KAFKA --> ML
    KAFKA --> DB
    KAFKA --> TP
    SEC -.-> DEC
    SEC -.-> LS
    SEC -.-> KAFKA
    OBS -.-> LS
    OBS -.-> STI
    OBS -.-> KAFKA
```

**Plain English.** The extractor works in three steps, with a database (the **landing
store**) between them. Step 1 copies each new audit block into the store exactly as it was
written. Step 2 splits the stored blocks into records, decodes them and tokenizes the
personal data. Step 3 waits for each transaction's end (ETR), stitches its records into one
event, and sends it to Kafka. Kafka appears only at the end. The store sits next to the
extractor and the audit files (on-prem under the default hosting option, §4), and nothing in
it is sent to Kafka until it has been decoded and tokenized. §3.1 explains the design.

### 3.1 Staged extraction with a landing store (proposed)

The mock's extractor does everything in memory in one pass: read block, group, decode,
publish (§2). The proposed production design splits that pass into three stages that hand
off through a relational landing store. The stages can run as one process at first; the
store between them is what matters.

```mermaid
flowchart LR
    AF["Audit file<br/>(read-only share)"] --> S1["Stage 1: Capture<br/>poll for complete blocks"]
    S1 -->|"block + cursor,<br/>one DB transaction"| T1[("audit_blocks<br/>raw 5,400-byte blocks")]
    T1 --> S2["Stage 2: Decode<br/>split records, decode,<br/>tokenize PII"]
    S2 --> T2[("audit_records<br/>one row per record,<br/>in stream order")]
    T2 --> S3["Stage 3: Stitch<br/>on ETR, gather the txn's<br/>records, build CloudEvent"]
    S3 --> T3[("outbound_events<br/>outbox")]
    T3 --> PUB["Publisher<br/>send, then mark sent"] --> K["Kafka"]
```

**The stages**

| Stage | Reads | Writes | Needs to know about the audit layout |
|-------|-------|--------|--------------------------------------|
| **1. Capture** | New complete blocks from the audit file | `audit_blocks` row (AFN, block offset, raw bytes, SHA-256, captured time) **and** the capture cursor, in the same database transaction | Very little: block size (DMSII default 5,400 bytes, DMSII_SPEC §4.3), file naming and rollover (DMSII_SPEC §4.1), and how to tell a block is final (see trade-offs) |
| **2. Decode** | Undecoded `audit_blocks` | `audit_records` rows: position (AFN, ABSN, block offset, entry index), record type, whatever transaction-link fields the layout carries, dataset, record address, decoded fields (**tokenized**), decode status, decoder/layout version | Nearly everything: block header, record boundaries and type codes, where any link fields sit, dataset/address encoding, CFM field layout |
| **3. Stitch** | `audit_records` in stream order, up to each transaction's ETR | `outbound_events` row: event id, transaction key, CloudEvent payload, status, **and** the stitch cursor, in the same database transaction | The grouping rule (which images belong to which transaction) and which records form a CREATE / MODIFY / DELETE |
| **Publisher** | Unsent `outbound_events`, in outbox order | Kafka; then marks the row sent | None |

**Why stage it**

1. **Capture can start before the format is understood.** Stage 1 barely depends on the
   record layout, so it can run against the real system early. Every block is kept while the
   record layout (risk #1) is still being worked out, and after the mainframe purges its old
   audit files.
2. **Wrong decoding is fixable.** When our understanding of the layout improves, re-run
   Stage 2 (and 3) over the stored blocks. Nothing has to be re-captured, as long as the
   blocks are still within `audit_blocks` retention. Re-runs are cleanest before events reach
   consumers (see *Corrections* below).
3. **It helps reverse-engineer the format.** Make known test changes in Miser, find their
   blocks in `audit_blocks`, and compare bytes against what changed (DMSII_SPEC §4.4–4.6).
4. **Crash safety is simpler.** Each stage has its own bookmark, saved in the same database
   transaction as its output. A crash can never leave half a block captured or a cursor
   ahead of its data. This replaces the mock's cursor-at-QP approach, which saves "end of
   this block" at a QP. If real DMSII packs more records after a QP in the same block, a crash
   right after that save would skip them. The mock flushes a block at every QP, so it never
   hits this case.
5. **Events go out at ETR, not QP.** Stage 3 builds an event as soon as a transaction
   ends, so latency does not depend on quiet points (see §6, *Latency under load*).
6. **Long and multi-block transactions are easy.** Records wait in the store, not in
   memory, however many blocks or audit files a transaction spans.
7. **Transaction grouping can be redone.** If the real correlation mechanism turns out
   different from the interim one, re-run Stage 3 with the corrected rule.
8. **It is queryable evidence.** "What was read, what was decoded, what was sent" is a
   query, which supports the SOW's *reliable detection* success criterion and the
   feasibility report.

**Trade-offs and rules**

- **Knowing when a block is final.** The mock decides a block is ready when the file is long
  enough to hold it. That is only safe if DMSII writes each block once, complete. If it
  pre-allocates audit files or rewrites a partly filled block, a size check alone would
  capture empty or partial blocks. Mitigations: re-read recent blocks and re-capture any whose
  checksum changed, and use the ABSN in the block header once its position is known. Confirm
  the write behaviour with the Core Team (§8.2).
- **PII at rest.** `audit_blocks` holds raw bytes containing EBCDIC PII, so it needs the same
  protection as the audit files themselves: encrypted, least-privilege access, separate from
  the decoded tables, and a retention limit. `audit_records` stores only tokenized fields. See §5.
- **Corrections after publishing.** The event id is built from the record's position
  (`{afn}-{block}-{txn}-{dataset}-{addr}`, `datastream/app/assembler.py`), not its content.
  If Stage 2 is re-run after events were sent, a corrected event gets the same id and
  consumers drop it as a duplicate. If the grouping rule changes, ids change and consumers
  receive both the old and the new version. Before consumers exist (the POC), re-run freely.
  After that, define a correction policy, e.g. a correction event type that references the
  original id, or a decoder version in the id.
- **Order comes from position, never time.** Every query that stitches or replays sorts by
  (AFN, ABSN, block offset, entry index), not by timestamps or insert order.
- **It does not solve transaction correlation.** Stage 3 still needs the real link between
  BIO/DSM images and their transaction (§8.2). Stage 2 can only store the link fields the
  layout actually has; if linking turns out to be positional, the rule lives entirely in
  Stage 3. The store only makes it cheap to try a rule and redo it.
- **The publisher is at-least-once.** Send, then mark as sent; on restart, resend anything
  unmarked. A crash between the two re-sends that event with the same `event_id`, which
  consumers drop. This is the standard *transactional outbox* pattern.
- **One more component to operate and pay for.** It needs backup, monitoring, and purge
  jobs, and belongs in the roadmap's cost estimate. The extra latency is expected to be
  milliseconds to about a second per stage hand-off (to be measured), within "near real time."
- **Tokenizing at decode** means a tokenization change also requires a Stage 2 re-run, and
  tokens must be deterministic so a re-run produces the same token for the same value.

**Store choice.** A relational database (Postgres, or SQL Server if that is the bank's
standard) in the extraction tier, next to the extractor. It is easy to inspect during the
POC and is a normal production pattern. The repo's Postgres scaffold
(`datastream/app/postgres_sink.py`) has reusable connection code, but its tables
(`miser_events`, `miser_current_state`) are for the consumer side, not the landing store.

**Alternatives considered**

| Option | Verdict | Reason |
|--------|---------|--------|
| **Landing store + outbox** (proposed) | Recommended | Reasons above. |
| **In-memory, single pass** (the mock today) | Fine for the mock, weak for production | No replay or re-decode; state lost on crash; cursor tied to quiet points; long transactions held in memory. |
| **Kafka as the store**: the extractor publishes decoded records to an internal topic; a stream processor (Kafka Streams / Flink) stitches at ETR | Viable if the bank is standardizing on Kafka | Fewer databases, but harder to query and debug during a POC; replay is limited by topic retention; crash-safe hand-off needs Kafka transactions (standard in Apache Kafka, but Premium/Dedicated-only and in preview on Event Hubs, see §4.4); keeping raw bytes for re-decode would put untokenized PII in a topic. |
| **Decode → Kafka → database → stitch → Kafka** | Not recommended | Two hops and two systems to keep in sync, with no benefit over either option above. |

### 3.2 Component-by-component rationale

| Component | Recommendation | Why |
|-----------|----------------|-----|
| **Change source** | The DMSII **audit trail** | Already produced by Miser; complete, ordered, contains before/after images. No change to the core system. Alternatives (application hooks, polling tables) are invasive or lossy. |
| **Audit access** | A **read-only mounted share or scheduled transfer** of audit files off the mainframe | Keeps load off the mainframe; no software installed on the MCP host. Whether the extractor reads only *closed* audit files or also the *active* one determines latency — the mock reads completed blocks of the active file. The exact access method must be confirmed with the Core Team (see §8.2). |
| **Extractor** | The datastream design from this repo (block-safe reader, transaction assembler, configurable decoder, integrity checks, dedupe, CloudEvents formatter), **split into capture / decode / stitch stages** (§3.1) — **custom, reading the audit logs directly** | Proven end-to-end in the mock. Configurable layout de-risks the unknown real format. Avoids a vendor-tool licence and keeps the pipeline under the team's control. The trade-off is that the audit byte layout must be confirmed from real files (risk #1). |
| **Landing store** | On-prem relational database holding raw blocks, decoded records, the outbox, and each stage's cursor (§3.1). Replaces the mock's cursor file and published-id log | Capture is safe before the layout is known; re-decode and replay without the mainframe; atomic per-stage bookmarks; queryable evidence. Must be secured like the audit files (§5). |
| **Event backbone** | **Kafka** (the transport being explored), topics per domain, **partition key = `member_nbr`** | Officially supported CloudEvents binding; per-customer partitioning guarantees ordering of all changes for one customer; retention lets consumers replay/catch up (bounded by the platform — see §4.4). |
| **Event format** | **CloudEvents 1.0, structured mode** in the POC; binary mode as a production option | SOW requirement. Structured mode is transport-agnostic (same JSON works on Kafka, Kinesis, Event Hubs, SQS), easiest to validate and inspect. Binary mode (attributes in `ce_*` Kafka headers) adds header-based routing and schema-registry friendliness later. Use the documented CloudEvents extensions `partitionkey` (= `member_nbr`), `sequence` (= ABSN/position, for ordering) and `dataclassification` (see §5). |
| **Schema registry** | Version event schemas (`schema_version` today; a registry in production) | DASDL layouts change over time (DMSII "reorganizations" / update levels change the audit record format); consumers must not break. |
| **Dead-letter / quarantine** | Route invalid or undecodable events to a separate topic | Never silently drop a change; make failures visible and recoverable. |
| **Current-state store** | Optional consumer materializing latest record state (upsert on MODIFY, remove on DELETE) | Gives query access without touching the mainframe. The repo's Postgres scaffold defines the `miser_current_state` table but the upsert logic is not implemented yet. |
| **Security** | Tokenize/mask PII at the extractor before publish; RBAC at the consumption layer; encryption in transit and at rest | SOW security pillar; see section 5. |
| **Observability** | Events/sec by operation, decode/validation failures, extractor lag vs. audit head, consumer lag | Operational viability is a SOW criterion; the risky failures are silent, so metrics must surface them. |

### 3.3 Why "read the audit trail" and not another approach

| Approach | Verdict | Reason |
|----------|---------|--------|
| **Read the DMSII audit trail with a custom extractor** (chosen) | Best fit | Non-invasive, complete, ordered, before/after included, already exists. No vendor licence; pipeline fully under the team's control. Cost: the audit byte layout must be confirmed from real files. |
| Modify Miser to emit events | Not recommended | Changes a vendor core system; high risk, vendor dependency, long lead time. |
| Periodically poll/diff tables | Not recommended | Misses intermediate changes and deletes, adds mainframe load, not near-real-time. |
| Vendor replication tools — **Rocket Databridge** (formerly Micro Focus) or **Unisys Data Exchange** | Considered, **not in scope** | Databridge reads the same audit trail and understands the proprietary format; Data Exchange is Unisys's comparable near-real-time DMSII replication product. Both are licensed products with host components installed on the MCP mainframe, and both target database replication rather than event publishing. Kept as a documented fallback if the audit layout cannot be confirmed; Databridge's public docs remain a useful reference for format facts (see DMSII_SPEC.md). |

---

## 4. Hosting decision: Unisys-adjacent vs. Azure

### 4.1 The question

Where should the **extractor** and the **event backbone** run — next to the mainframe
(on-prem / Unisys-adjacent) or in **Azure**?

### 4.2 Recommendation: do **not** decide now — deliver it as a POC recommendation

**Rationale.** The hosting choice depends on facts the POC is meant to discover, and that
are not yet known:

1. **How the audit trail files can be accessed** (mounted share, scheduled transfer, other).
   If access is only possible from inside the datacenter, part of the solution *must* run
   on-prem regardless of preference.
2. **Where Miser itself will run.** Unisys offers *ClearPath MCP Software Series for
   Microsoft Azure*, in which the MCP operating system runs directly on Azure. If the
   client is considering (or already planning) that move, "Unisys vs. Azure" is a question
   about the mainframe, not just the extractor — and Option D below becomes the natural
   target. This must be confirmed with the Core Team before any hosting decision.
3. **Latency requirements** for "near real-time." Sub-second targets favor extraction close
   to the source; seconds-to-minutes tolerate a cloud hop.
4. **Data volume and egress**, which drive cloud cost.
5. **Data residency, security, and compliance constraints** on moving raw audit data (which
   contains PII) off-premises.
6. **Existing enterprise direction** — the SOW's stated goal is a phased transition to
   cloud-native capabilities, which sets the *destination*, not necessarily the first step.

Deciding before these are known risks either over-building on-prem (working against the
cloud goal) or committing to Azure before confirming the mainframe can be reached from it.
The POC should **surface these facts and recommend**, and the Feasibility Assessment Report
should carry the decision to the Core Team and Enterprise Architecture for approval — which
is exactly the SOW's stakeholder-approval success criterion.

### 4.3 The four options

```mermaid
flowchart LR
    subgraph A["Option A: All on-prem"]
        A1["Mainframe"] --> A2["Extractor (on-prem)"] --> A3["Kafka (on-prem)"] --> A4["On-prem consumers"]
    end
```

```mermaid
flowchart LR
    subgraph B["Option B: Hybrid (recommended default)"]
        B1["Mainframe"] --> B2["Extractor<br/>(on-prem, near source)"] --> B3["Azure Event Hubs<br/>(Kafka API) or Kafka/MSK"] --> B4["Cloud consumers:<br/>analytics, AI/ML, digital"]
    end
```

```mermaid
flowchart LR
    subgraph C["Option C: Extractor + backbone in Azure, mainframe on-prem"]
        C1["Mainframe (on-prem)"] -->|"audit files transferred<br/>or mounted to cloud"| C2["Extractor (Azure)"] --> C3["Azure Event Hubs / Kafka"] --> C4["Cloud consumers"]
    end
```

```mermaid
flowchart LR
    subgraph D["Option D: Mainframe itself on Azure (ClearPath MCP Software Series for Azure)"]
        D1["Miser on MCP<br/>running in Azure"] --> D2["Extractor (Azure,<br/>same VNet)"] --> D3["Azure Event Hubs / Kafka"] --> D4["Cloud consumers"]
    end
```

| Option | Pros | Cons | When it fits |
|--------|------|------|--------------|
| **A. All on-prem** | Simplest mainframe access; no egress of raw audit data; lowest latency | Works against the stated cloud direction; on-prem Kafka to operate; consumers still on-prem | Strict residency rules forbid moving raw audit data; or a short-term stepping stone |
| **B. Hybrid** *(recommended default while Miser stays on-prem)* | Extractor sits next to the source (reliable access, low latency); only **structured, tokenized events** cross to the cloud (not raw audit bytes); consumers land where the SOW wants them | Two environments to operate; secure on-prem-to-cloud link required | Most likely real-world constraint set; supports a phased cloud transition |
| **C. Extractor + backbone in Azure** | Single cloud environment for everything new; simplest long-term ops | Requires reliable transfer/mount of mainframe audit files into Azure (often the hardest part); raw PII leaves the datacenter before tokenization; latency added by transfer | Only if audit-file access from Azure is confirmed feasible and compliant |
| **D. Mainframe on Azure** | Audit files and extractor in the same cloud network — the access problem disappears; everything cloud-native | Depends entirely on a separate, much larger decision (rehosting Miser's MCP environment on Azure) that is outside this POC's scope | Only if the client is already pursuing ClearPath MCP on Azure |

**Default recommendation: Option B (hybrid)** — unless the Core Team confirms that Miser is
moving to Azure, in which case Option D is the target and the POC should be built to run
there. Under B, keep the extractor close to the mainframe where access is dependable and PII
can be tokenized *before* anything leaves the premises; publish standards-based events to a
cloud backbone (Azure Event Hubs with its Kafka-compatible endpoint, or managed Kafka) where
the cloud consumers live. This satisfies the SOW's cloud direction while respecting the
practical realities of mainframe access. It also makes a later move to C or D incremental:
the backbone and consumers are already in the cloud, so only the extractor relocates.

### 4.4 Platform facts that constrain the choice (verified against vendor docs)

| Fact | Implication |
|------|-------------|
| Event Hubs' Kafka endpoint requires **Standard, Premium or Dedicated** tier (Kafka protocol 1.0+). | Basic tier is not an option. |
| Event Hubs retention is **7 days (Standard) / 90 days (Premium, Dedicated)**; Kafka clusters can retain indefinitely. | "Consumers replay from retention" is bounded on Event Hubs; use Event Hubs Capture (to Blob/ADLS) for long-term archive, or self-managed Kafka if longer replay is required. |
| Event Hubs delivery is **at-least-once**; Microsoft explicitly recommends the idempotent-consumer pattern. | Our dedupe-on-event-id design is exactly this pattern; consumers must also dedupe. |
| Kafka compression on Event Hubs is **Premium/Dedicated only**; Kafka transactions are **Premium/Dedicated, in public preview**. | Affects tier choice if either is needed. |
| Kafka has **no native dead-letter queue**; a DLQ is a topic you implement. | Our "dead-letter / quarantine topic" is a pattern, not a platform feature. |
| Unisys **ClearPath MCP Software Series for Azure** exists (announced 2020). | Option D is real, not hypothetical; confirm whether it is on the client's roadmap. |

### 4.5 What the POC should measure to inform the decision

- Confirmed **audit access method** and whether it is reachable from Azure.
- **Extractor lag** (time from change to event) under realistic and concurrent load.
- **Event volume** (events/sec, bytes/sec) to estimate egress and Event Hubs/Kafka sizing.
- **Compliance findings** on moving raw audit data vs. tokenized events off-prem.
- Whether the client is pursuing **ClearPath MCP on Azure** (decides between B and D).

---

## 5. Security and privacy architecture

The SOW requires data-centric controls: tokenization, masking, RBAC, and governance.

```mermaid
flowchart LR
    RAW["Raw audit image<br/>(contains PII)"] --> EXT["Extractor"]
    EXT --> TOK["Tokenize / mask<br/>sensitive fields"]
    TOK --> CE["CloudEvent<br/>+ dataclassification tag"]
    CE --> BUS["Event backbone<br/>(TLS in transit,<br/>encrypted at rest)"]
    BUS --> R1["Role: analytics<br/>(masked view)"]
    BUS --> R2["Role: ops / audit<br/>(full change history)"]
    BUS --> R3["Role: digital banking<br/>(scoped fields)"]
    VAULT["Token vault / KMS"] -.-> TOK
    VAULT -.-> R2
```

| Control | Where | Recommendation |
|---------|-------|----------------|
| **Tokenization / masking** | In the extractor, **before publish** | Protect tax id, name, DOB, address at the source so raw PII never enters the backbone. Reversible tokenization (via a vault) for roles that need it; irreversible masking for analytics. |
| **Data classification** | On each event | The documented CloudEvents **Data Classification extension** (`dataclassification`, optionally `datacategory` / `dataregulation`) so routing and access policies can key off it. |
| **RBAC** | At the **consumption layer** | Access is decided by *who reads which topic/API with which role*, not by a per-event "who may see this" field. Field-level protection + role-scoped topics/APIs is more precise than an event-wide access level. |
| **Encryption** | Transport and storage | TLS to the backbone; encryption at rest for topics, state stores, and any current-state DB. |
| **Governance** | Schema registry + classification + audit logging of access | Supports the SOW's data-governance requirement and future AI/ML and third-party use. |
| **Audit source access** | The share / transfer and the extractor host | The audit files hold every customer's full record *and* every previous value (before images). Read-only, least-privilege service account; encrypted transfer (SFTP, SMB3 encryption); network segmentation; access logged. |
| **Source tampering** | Extractor | Anyone who can write to the share can inject fake changes. Keep the source read-only to the extractor, and alert on ABSN gaps, repeats, or regressions. |
| **Before images** | Tokenization step | Masking must cover `before` as well as `after`; a MODIFY otherwise leaks the old address, name, or tax id. |
| **Landing store** | Extraction tier database (§3.1) | `audit_blocks` holds raw audit bytes, so protect it like the audit files: encrypted at rest, its own restricted role, not readable by the decode tables' users, purged after a set retention period. `audit_records` and the outbox hold only tokenized fields. Keep the store in the same environment as the audit files and extractor, so raw bytes never travel further than the audit files already do (on-prem under hosting Options A and B). |
| **Undecodable images** | Quarantine / dead-letter | An image that fails to decode is kept as raw hex, which bypasses field-level masking but still contains PII (EBCDIC). The quarantine store needs the same encryption and access control as the raw audit files. |
| **Logs and local files** | Extractor host | No PII in application logs or stdout. Any local event or state file is encrypted and access-controlled. |
| **Integrity vs. authenticity** | Event checksums | Plain SHA-256 proves the bytes were not *accidentally* altered, but anyone who changes an event can recompute it. Use an HMAC with a vaulted key, or a signature, if consumers must trust that an event came from the extractor. |
| **Identifiers in keys and headers** | Kafka message key / CloudEvents attributes | The partition key and `subject` / `partitionkey` are visible without decrypting the payload. If `member_nbr` is sensitive at this site, key on a token of it. Tokens must be deterministic so the same customer always lands on the same partition. |
| **Retention and erasure** | Backbone and consumers | Events persist for the retention window (7–90 days on Event Hubs, longer on Kafka). Tokenizing at source means erasure can be done in the vault rather than by rewriting topics. |
| **Parser robustness** | Reader / decoder | The audit bytes are untrusted input to the parser; validate record lengths and bounds so a corrupt or hostile block cannot crash the extractor or exhaust memory. |

**Not yet implemented in the mock:** tokenization/masking and the classification attribute.
The mock also writes full PII to stdout, `events.jsonl`, and the quarantine file. That is
fine for synthetic data, but production must not. These are listed as outstanding work in
section 8.

---

## 6. Reliability and operations

| Concern | Design |
|---------|--------|
| **Delivery guarantee** | Mock: publish → record id as published → advance cursor (§2.1). Proposed: each stage saves its output and its cursor in one database transaction; the outbox publisher sends, then marks sent (§3.1). Both are at-least-once with a stable `event_id`; consumers drop repeats. |
| **Ordering** | Partition by `member_nbr` so all changes for one customer are ordered. Publish in commit (ETR) order. |
| **Concurrency** | Correlate before/after images by the transaction key. In the mock this is an opt-in per-record tag; in production, use the real DMSII correlation mechanism once confirmed. |
| **Latency under load** *(designed, not built)* | The mock publishes only at a quiet point (QP), which is written only when no transaction is open. Under steady concurrent load QPs may be rare, so events would queue and lag would grow. Production should publish each transaction at its ETR; the staged design (§3.1) does this, and its cursors no longer depend on QPs. |
| **Aborted transactions / reversals** *(not yet designed)* | DMSII rolls back aborted transactions. Per Databridge's documentation, a replicator then has to apply "update reversals" for the rolled-back work, which implies the audit trail records both the original images and their undo. The extractor must either suppress uncommitted work (emit only at commit) or emit explicit compensating events. The mock does not model aborts; this is open work and must be confirmed against real audit files. |
| **Schema change (DMSII reorganization)** *(not yet designed)* | A DASDL change creates a new "update level" and changes the audit record layout from that point. The extractor must detect the level change and switch layouts; events must carry the schema version. Currently only `schema_version` exists. |
| **Failure handling** | Invalid/undecodable events → dead-letter topic with the raw bytes preserved; never dropped silently. |
| **Restart / replay** | Mock: durable cursor at quiet points. Proposed: per-stage cursors in the landing store; Stages 2–3 can be re-run over stored blocks for as long as `audit_blocks` is retained. Consumers can replay within the backbone's retention window (see §4.4). |
| **Observability** | Events/sec by operation, decode and validation failures, extractor lag vs. audit head, consumer lag, dedupe hits. Alert on lag and on any decode failure (a silent-corruption signal). |
| **Schema evolution** | Version every event; registry in production. |
| **Bounded state** | The POC's published-id log grows unbounded; production should bound it (e.g. retain ids for the Kafka retention window). The landing store needs purge jobs per table: raw blocks by retention policy, sent outbox rows after the backbone's retention window. |

---

## 7. Consumption patterns

| Pattern | How | Notes |
|---------|-----|-------|
| **Current-state materialization** | Consumer upserts `after` on CREATE/MODIFY, deletes on DELETE, keyed by record identity | Gives a queryable copy without touching the mainframe. The repo's Postgres scaffold defines the table; upsert logic is not implemented. Note: Kafka log-compaction tombstones only work in CloudEvents *binary* mode. |
| **Analytics / lakehouse** | Sink events to object storage / warehouse | Masked view; classification attribute drives what lands where. |
| **AI / ML** | Consume masked or tokenized events as feature streams | Governance via classification and RBAC. |
| **Digital banking / integrations** | Subscribe to relevant topics; react in near real time | Role-scoped topics or an API façade. |
| **Transport portability** | CloudEvents structured mode | Same event JSON works on Kafka, Azure Event Hubs, Kinesis, EventBridge, SQS — the backbone choice does not lock the event format. |

---

## 8. Outstanding work (what is still to be done)

Grouped by whether the mock can do it now or it needs the real system.

### 8.1 Can be done in the mock now
- **Staged extraction with a landing store** (§3.1): capture raw blocks, decode into `audit_records`, stitch at ETR into an outbox, publish from the outbox. Builds on the Postgres scaffold.
- **PII tokenization/masking + `dataclassification` extension** on customer events (security pillar), covering `before` and `after`, and keeping PII out of stdout, local files, and the quarantine.
- **HMAC-sealed event checksums** (keyed integrity instead of plain SHA-256).
- **Publish at ETR instead of only at QP**, so lag stays bounded under concurrent load.
- **Wire the Kafka producer** to publish CloudEvents keyed by `member_nbr` with the `partitionkey` and `sequence` extensions (consumption story).
- **Model aborted transactions** in the mock audit writer and define the extractor's behaviour (suppress vs. compensating event).
- **Model a layout/update-level change** and prove the extractor switches schema versions.
- **Metrics / lag counters** and a run summary (operational viability).
- **Audit filename pattern and EBCDIC code-page configurability** (two documented low-effort unknowns; real MCP names are `MISERAUDIT0001`-style per DMSII_SPEC §4.1, the mock uses `MISER_AUDIT_0001`).
- **Bound the dedupe store**.
- **Concurrency test coverage** for more interleaving patterns.

### 8.2 Needs access to the real system / stakeholders
- **Confirm CFN = CFM** with the Core Team. (FIS AffinityEdge RCIF docs show the customer
  master is the CFM- dataset and no CFN dataset exists; the CFM field catalog — names, lengths,
  classes — is documented in DMSII_SPEC §5.1.)
- **Confirm Miser's DMSII database is audited** (DASDL `AUDIT` option) — precondition for the whole approach.
- **Obtain the CFM DASDL** (for record order/offsets and site-specific fields) and **sample real audit files** — resolves the #1 risk (audit byte layout).
- **Confirm the real transaction-correlation key** with a DMSII SME.
- **Confirm how aborted transactions appear** in the audit trail and how downstream should treat them.
- **Confirm how often DASDL reorganizations occur** and how update levels are communicated.
- **Confirm the audit-file access method** (share / transfer), whether the *active* audit file can be read, and whether access is reachable from Azure.
- **Confirm how DMSII writes audit blocks**: how often it flushes, whether it pre-allocates audit files, and whether it ever rewrites a partly filled block. This decides how capture knows a block is final (§3.1).
- **Confirm whether ClearPath MCP on Azure is on the client's roadmap** (decides hosting Option B vs. D).
- **Required event-visibility latency** (closed-file-only reading vs. active-file tailing).
- **Event Hubs tier / retention needs** (7-day Standard vs. 90-day Premium vs. self-managed Kafka).
- **Define PII classification and RBAC roles** with data governance.
- **Volume and SLA targets.**

### 8.3 Deliverables for the Feasibility Assessment Report
- This architecture, refined with the answers above.
- Hosting recommendation (section 4) with measured lag/volume and compliance findings.
- Production roadmap with effort, timeline, and cost — dependent on the hosting decision.

---

## 9. Decision log

| # | Decision | Status | Rationale / notes |
|---|----------|--------|-------------------|
| 1 | Change source = DMSII audit trail | **Decided (POC)** | Non-invasive, complete, ordered. |
| 2 | Event format = CloudEvents 1.0, structured mode | **Decided (POC)**; binary mode as production option | SOW requirement; transport-agnostic; easiest to validate. |
| 3 | Backbone = Kafka (Event Hubs Kafka API acceptable) | **Working assumption** | Being explored by the team; official CloudEvents binding; per-customer partitioning. |
| 4 | Partition key = `member_nbr` | **Recommended** | Per-customer ordering. |
| 5 | At-least-once delivery, deduped on event id + commit-before-cursor | **Decided (POC)** | Proven in mock. Consumers also dedupe on `event_id`. |
| 6 | Transaction correlation | **Interim** (opt-in tag) | Real DMSII key to be confirmed. |
| 7 | Tokenize PII at the extractor, before publish | **Recommended** | Raw PII never enters the backbone. |
| 8 | **Hosting: Unisys-adjacent vs. Azure** | **Deferred — deliver as POC recommendation** | Depends on access method, latency, volume, compliance, and whether Miser itself moves to Azure (ClearPath MCP on Azure). **Default: hybrid** (extractor on-prem, backbone + consumers in Azure); **Option D if the mainframe moves**. |
| 9 | Custom audit-log extractor vs. vendor tool (Databridge / Data Exchange) | **Decided: custom extractor** | Project scope is reading the audit logs directly. Vendor tools are a documented fallback and a format reference only. |
| 10 | Aborted-transaction (reversal) handling | **Open** | Not modeled in the mock; needs real-audit confirmation and a downstream policy. |
| 11 | DMSII reorganization / update-level handling | **Open** | Only `schema_version` exists today. |
| 12 | Staged extraction through a landing store next to the extractor (raw blocks → decoded records → outbox → Kafka) | **Proposed** | Capture can start before the audit layout is confirmed; re-decode and replay without the mainframe; atomic per-stage cursors; publish at ETR. Kafka is used only for finished events. Needs a correction policy for re-runs after publishing. Alternative: Kafka as the store with a stream processor (§3.1). |
