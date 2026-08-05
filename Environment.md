### Environment

To build a robust probability engine for an AI life simulation, you need to break weather down into categories that dictate **agent behavior** (seeking shelter, changing clothes, hoarding resources, migrating) and **environmental states** (crop growth, structural damage, path blocking, fire risk).

The ultimate programmatic breakdown of weather events is categorized by their logical impact on your AI agents and simulation grid:

---

## 1. Liquid Precipitation (Hydrological Impact)

These events primarily impact agent movement speed, visibility, comfort, and environmental variables like soil moisture, water bodies, and structural decay.

| Weather Event | Agent Traversal Modifier | Key AI Action Triggers | Environmental Shifts |
| --- | --- | --- | --- |
| **Drizzle / Light Rain** | Negligible reduction | Equips umbrellas/rain gear; slight comfort dip. | Slow soil saturation; fires extinguish slowly. |
| **Heavy Downpour** | Moderate speed reduction | Cancels outdoor leisure; paths home prioritize indoor navigation. | Rapid flooding; dirt roads become muddy (traversal penalty). |
| **Cloudburst / Flash Flood** | Severe path blocking | Emergency evacuation mode; agents seek immediate high ground. | Destroys low-lying structures; sweeps away items left outdoors. |
| **Acid Rain** | Health decay over time | Wear specific hazmat protective gear; hide indoors. | Corrodes structures; kills crops; lowers water quality. |

---

## 2. Frozen & Solid Precipitation (Thermal & Friction Impact)

These events introduce thermal stress, slip mechanics, and long-term environmental accumulation that alters the map layout.

- **Flurries / Light Snow:** Agents change to winter clothing layers. Minor visual occlusion.
- **Heavy Snowfall:** Triggers pathfinding updates (agents avoid un-shoveled tiles). Traversal speed drops across the entire map.
- **Blizzard:** Extreme visibility reduction (lowers AI perception radius); frostbite risk (rapid health decay); agents completely refuse to go outside unless survival-rationing forces it.
- **Sleet / Freezing Rain:** Creates an "Icy Surface" state on the environment grid. AI agents have a random probability to trip/fall, causing minor injuries.
- **Hailstorm:** Fast-moving kinetic projectiles. Agents seek rigid roofs immediately; high probability of smashing crops, greenhouse glass, or vehicle windows.

---

## 3. Atmospheric & Visibility Conditions (Perception Impact)

These directly modify the AI’s **sensory components** (raycasts, detection radiuses, and stealth coefficients).

- **Mist / Light Fog:** Decreases maximum ranged combat or tracking distances by 20–30%.
- **Dense Fog:** Severe perception clamp. Agents move significantly slower to avoid collisions; stealth/crime actions have a much higher success rate due to low detection.
- **Smog / Smoke Plume:** Air quality index drops. Agents experience stamina penalties and cough (revealing their audio location to other nearby agents).
- **Sandstorm / Dust Storm:** Blends visibility restriction with physical damage. Destroys machinery left uncovered; abrasive damage to structures; forces breathing mask usage.

---

## 4. Wind & Air Pressure Events (Kinetic & Spatial Impact)

Wind shifts move entities, spread fire, and alter the trajectories of projectiles or airborne pathogens in your simulation.

- **Gale / High Winds:** Diverts projectile physics (arrows, bullets, spores); knocks down light items (fences, signs).
- **Squall Line:** Sudden, high-velocity wind spikes paired with rain. Drastically increases the probability of tree falls or power outages.
- **Tornado / Cyclone:** High kinetic chaos. Pulls agents/objects into its radius; total destruction of grid entities; triggers absolute panic states in AI action logic.

---

## 5. Thermodynamic & Electrical Events (Metabolic & Systemic Impact)

These directly manipulate the thermodynamic variables of the world, testing the metabolic boundaries of the agents.

- **Heatwave:** Severe thirst decay multiplier; water resource consumption spikes; agents prioritize shade tiles or air-conditioned zones; triggers lethargy states (lower work productivity).
- **Cold Wave:** Severe calorie burn multiplier; fuel/heating resource hoarding increases; freeze risk to stagnant water bodies.
- **Dry Thunderstorm (Lightning-only):** High risk of generating wildfire tiles due to lightning striking dry foliage. Agents stay indoors but don't worry about rain.
- **Severe Thunderstorm:** Combines flash flooding, lightning strikes, and high winds. Electrocution risk if standing near tall grid structures (trees, towers); power grid failures force AI to use flashlights/generators.

---

## 6. Microclimates & Secondary State Effects

These are prolonged ambient states caused by preceding weather events that fundamentally shift the probability weights of agent decisions.

- **Drought:** Prolonged lack of rain. Water tiles dry up; crop growth ceases; AI switches to water rationing and food preservation algorithms.
- **Overcast / Severe Cloud Cover:** Low solar lux levels. Solar panels generate minimal power; nocturnal AI agents or predators may extend their active hours.
- **Muggy / High Humidity:** Speeds up food spoilage rates in agent inventories; accelerates mold/bacterial growth states in the simulation grid.

## Weather Shifting to another

Instead of running a single monolithic random selector, use a **Markov Chain** or layered **Perlin Noise** matrix to transition weather events smoothly.

For example, a high-temperature state combined with low humidity shifts the probability map toward a `Heatwave` or `Dry Thunderstorm`, which then introduces `Wildfire` variables to your AI agent decision trees.
