# Fabric Token Dashboard architecture

The installer moves daily usage aggregates from one APIM gateway into a native Fabric Real-Time Dashboard. It is a rolling snapshot refreshed by the operator or an approved external runner, **not** a streaming ingestion pipeline.

```mermaid
flowchart LR
    subgraph Azure["Azure source"]
        APIM["Azure API Management"]
        LA["Log Analytics<br/>Gateway + LLM resource logs"]
        APIM -->|Diagnostics| LA
    end
    subgraph Ops["Approved runner"]
        CLI["Python installer / refresh<br/>Join, deduplicate, map and aggregate"]
        Map["Local mappings<br/>Graph department lookup optional"]
        Map -.-> CLI
    end
    subgraph Fabric["Restricted Fabric workspace"]
        Stage["Eventhouse KQL database<br/>TokenUsageDaily_Staging"]
        Daily["TokenUsageDaily"]
        Log["TokenUsageLoadLog"]
        RTD["Real-Time Dashboard<br/>Overview · Agents · Teams · Users"]
        Stage -->|Verify, replace, verify| Daily
        Daily -->|KQL queries| RTD
    end
    LA -->|Scoped KQL results| CLI
    CLI -->|Daily aggregate rows| Stage
    CLI -.->|Best-effort run evidence| Log
```

[Download the editable Excalidraw diagram](architecture.excalidraw) and open it with [Excalidraw](https://aka.ms/excalidraw).

- **Source:** LLM records with correlation IDs are reduced to one row per model call before attribution via a left join. A missing gateway match does not remove the usage.
- **Runner:** Credentials are injected at runtime, and the local state binds each deployment to its intended tenant/workspace/source. Optional trusted user attribution uses keyed pseudonyms; it and Graph are off by default.
- **Fabric:** Only daily aggregates and operational metadata land in Fabric. Prompts, completions, bodies, names, emails and raw user IDs do not belong in any of the three tables. Staging protects the existing snapshot until verification passes; if replacement is unconfirmed or final verification fails, follow [snapshot recovery](OPERATIONS.md#snapshot-recovery).
- **Access:** Restrict the whole workspace and dashboard to authorized operators. The Teams display threshold and the Users label do not enforce access.
