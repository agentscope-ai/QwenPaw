# Practice task: model configuration

This is a design exercise without a live service. Use it to try the [worksheet](contributing.md) on a clean checkout. Propose your own layout. Record the revision and recheck these source observations if they differ from your branch.

## Brief

A user wants to change a global default, then configure a provider without losing their search. Show the direct Models entry, the settings host and one deep link. Keep management of models separate from provider credentials. Account for cloud variants, local management, custom providers and managed subscriptions. Leave API changes and real credential operations out of scope.

## Reproducible starting states

Use a synthetic cloud provider A with one configured model, and an available brand B with two variants. Include one local provider. Set chat to A and leave decision unset. Start with an empty search. Compare the same data at 1280 × 800 and 375 × 812 in light and dark. Record a baseline from the target build before making a visual claim. A written walkthrough alone leaves rendering unverified.

| Capability | Source observation | Boundary to test |
| --- | --- | --- |
| Global choice | [GlobalModelDefaults](../../console/src/pages/Settings/Models/GlobalModelDefaults.tsx) writes global scope. Only a populated decision slot has a clear action. | Distinguish unset from unreadable. Preserve agent and chat overrides. |
| Entry and discovery | [Page and tests](../../console/src/pages/Settings/Models/index.test.tsx) cover provider links, model management and grouped variants. | Search only for B. A is still configured. Distinguish no configured matches, no results and no configuration. |
| Provider edit | [ProviderConfigModal](../../console/src/pages/Settings/Models/components/modals/ProviderConfigModal.tsx) branches on subscription, enabled state and connection-check capability. | Preserve existing branches. A check succeeding does not persist a draft. Subscription enablement does not authorize editing credentials. |
| Partial reads | [useProviders](../../console/src/pages/Settings/Models/useProviders.ts) can receive a provider list while the global default read fails. | Explain which region is still usable. Keep failure separate from an intentional empty value. |

## Reviewer probes

- Run once as a simulated permitted editor, then with a denied response. Do not infer a real role from a visible button. The provider owner must confirm the actual permission contract before implementation.
- Try rejection before persistence, a lost response after submission, and failure to refresh after a successful write. Explain when a read is required before retry. Keep credentials out of fixtures and logs. The API owner must resolve any unconfirmed error semantics.
- Switch variants while a check is pending. Identify the owner of the response. Close the editor, verify return focus and reopen from the management link.
- Show what a reviewer could repeat now, what still needs a running build, and how to revert the affected surface. Keep legitimate layout alternatives open.

## Additional probes after the first walkthrough

- Assign synthetic models distinct chat and decision types. Check candidate eligibility against [the shared selector](../../console/src/pages/Chat/ModelSelector/modelSelectorModels.ts). Reopen each picker after changing model availability. A model name alone does not determine its type.
- Attempt to disable a referenced model. Show its current usage before the action. Record whether the target contract blocks the action, preserves an invalid reference or requires reassignment. When unknown, label the simulation assumption and request a decision before implementation.
- Extend the fixture with a brand that has five connection methods, only one configured, and another with both key-based and account-based access. Search a non-default variant. Verify that a brand count never masquerades as the number of connections and that the selected target remains explicit.
- Capture a narrow failed read, a long variant name, and a dark selected tab. Check the retry label, dialog close affordance, focus return and first visible actions. Record which entry points remain outside the prototype.

## Budget and recovery probes

- Load an inherited setting, a supported off setting and an explicit integer. Lower the maximum below a previously saved value. Compare displayed, draft and stored values on cancel and save. Trace the mapping in [ModelConfigEditor](../../console/src/pages/Settings/Models/components/modals/ModelConfigEditor.tsx). Never infer the meaning of an automatic label from the slider position.
- While editing one variant, simulate an external change to another. Stop any synchronization polling, interrupt a read after a write and retry the read. Demonstrate how to obtain fresh data without discarding the draft or repeating the write. Retain a reachable manual recovery path until the replacement is proven.
