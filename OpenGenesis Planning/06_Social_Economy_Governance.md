# 06 — Social, Economy & Governance

**Builds on:** 02 Stage 6 (consequences) · 04 (memory/social store) · Feeds: 07 (KPIs), 09 (depth roadmap).

Everything here is **emergent** — the sim provides mechanics, never scripts. If a village has no laws, there is no law system. If nobody trades, there is no market.

---

## 1. Communication & gossip (information as physics)

- Messages are world events (04 §4): range-limited, audible, overhearable.
- **Spread model:** a piece of information has `{content, confidence, origin, told_by, told_at}`. It propagates via `tell`/`gossip` actions with per-hop **distortion**: each retelling is a small drift (details added/lost, confidence shifted, source chain appended). After enough hops, rumors become unrecognizable — which is *the feature*: legends, myths, and slander all emerge from a simple diffusion mechanic.
- **Information asymmetry is real:** an agent knows only what it perceived or was told. That asymmetry is what makes trade, spying, and politics possible.

## 2. Reputation (three vectors, two channels)

| Vector | Meaning | Updated by |
|--------|---------|------------|
| **Trust** | reliability/honesty | kept promises, fair trades, truthful gossip |
| **Skill** | competence per domain | witnessed action outcomes (02 Stage 6) |
| **Disposition** | warmth/hostility | personal interactions, feuds, alliances |

Channels: **first-hand** (witnessed, high weight) and **hearsay** (gossip, low weight, distorted, source-trusted). Reputation lives in each agent's social store (04) — there is no global scoreboard; an agent's reputation is *what each other agent believes*, which is how a village can disagree about someone (the seed of factions).

## 3. Trade & economy

- **Barter first:** offers are messages with item lists; acceptance is an action; both sides must perceive the exchange (no silent item teleporting).
- **Price discovery:** agents value items by *their own* scarcity knowledge (what they've seen, what they need), not a global market. Price convergence emerges from repeated trades + gossip about deals ("iron costs 3 sheep now") — with distortion, so markets are locally noisy.
- **Currency emergence:** when a durable, verifiable, divisible item (shells, salt, later minted metal) gains convergent valuation, agents *invent* money. The sim never spawns currency; it can only be *adopted* — and adoption is a historical event (History log).
- **Supply/demand ripples:** a drought (Environment) shrinks grain supply → grain prices rise via gossip → hoarding becomes attractive → hoarding is *visible* (storehouses) → envy/theft/grain-riot events. The economy is a consequence engine, not a spreadsheet.
- **Middlemen & debt:** agents with good skill-reputation become natural intermediaries; debt emerges when an agent promises future payment (trust vector!). Default is a social event, not a law.

## 4. Norms & governance (the law ladder)

1. **Habits** — repeated behavior (everyone sleeps near the fire) — no enforcement, just expectation.
2. **Norms** — deviation causes *social* reaction (gossip, cold shoulder, reputation loss). Emergent from repeated interactions + observed reactions.
3. **Codified law** — requires the **writing** era tech (03): norms become claim-ledger entries with penalties. Enforcement = enforcer agents whose *reaction is itself an engine roll* (will the guard act? is the guard competent? is the guard corrupt?).
4. **Institutions** — councils, courts, priesthoods: roles agents can claim (with legitimacy = collective belief, not system fiat).

The sim tracks a **law registry** (world state, only editable via governance actions that pass engine rolls). Laws that conflict with agent self-interest get *violated* — enforcement is probabilistic and expensive, so over-legislation breeds corruption (a measurable world accumulator).

## 5. Conflict ladder

```
argument → insult → threat → duel → feud → war
```

- Each rung is engine-rolled (02); escalation is *chosen* by agents, not scripted.
- **Witnesses matter:** a duel witnessed by the village changes everyone's disposition vectors; an unwitnessed murder changes nothing socially (but the corpse is evidence — inspect action!).
- **War:** group-vs-group conflict with territory claims, casualties, and *post-war* consequences (grief, revenge cycles, refugee migration → new villages). Casualties feed lineages (04 §5) and the cruelty accumulator (02).
- **De-escalation:** treaties, bride/exchange gifts, shared-threat alliances (a wolf pack or drought can do what diplomats can't).

## 6. Culture & memes

- **Traditions:** repeated, witnessed, *told* behaviors gain cultural weight (a claim-ledger entry with high telling-count). Agents born later inherit them as "how we do things here" — with drift (03 §4.3 distortion).
- **Religion/myth:** emerges when origin stories (distorted gossip about real discoveries: "fire came from the sky-beast") get retold enough to acquire ritual weight. The sim never spawns gods; it *observes* their invention and logs it (History).
- **Culture boundaries:** two villages with disjoint gossip pools diverge — language drift, dress (crafted item styles!), and taboo (accumulator-driven, 02) make "culture" a measurable emergent property.

## 7. What the sim provides vs what agents make

| Provided (mechanics) | Emergent (agents make it) |
|----------------------|---------------------------|
| Messages, perception, witness sets | Gossip, rumor, slander, legends |
| Reputation vectors | Factions, feuds, alliances, marriages |
| Barter actions, item transfer | Prices, markets, currency, debt, hoarding |
| Law registry, enforcement rolls | Laws, courts, corruption, revolutions |
| Conflict ladder, engine rolls | Duels, wars, treaties, revenge cycles |
| Claim ledger, telling-count | Traditions, myths, religions, cultures |
