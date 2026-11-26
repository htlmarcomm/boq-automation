<!--
  MAPPING LOGIC: your own rules for component mapping, in plain language.

  Write below this comment, in ordinary sentences, the way you would explain it to a new
  colleague. The AI reads what each sentence MEANS, not only its words, and uses it together
  with everything the system already does (Item Master matching, technical checks, verified
  BOQ history, the built-in rules for dismantling, lifting and shifting, copper pipe...).

  Anything inside an HTML comment (like this whole note) is ignored, so you can leave notes to
  yourself. Do not type the comment end marker inside a note.

  HOW IT IS USED
  - Edit and save this file. The next mapping run picks it up; nothing to restart.
  - When the file has changed, the first run translates it into search rules (one AI call, kept
    until you edit it again). To see how it was understood, run in backend/:
        python -m scripts.check_logic
  - The AI also reads the full text for every line, so statements about judgement ("prefer...",
    "be careful with...") work even when they cannot become a search rule.

  WHAT IT CAN AND CANNOT DO
  - It can say what work a phrase really means, which Item Master wording to search for, what
    a line must not map to, and when something needs an engineer's review.
  - It can never override the safety checks: only Item Master records are used, sizes / models /
    materials must still match, excluded brands stay excluded, supply is never mapped to
    installation. Conflicting statements are flagged for you, not guessed.

  TIPS
  - One idea per bullet. Say WHEN it applies and WHAT to do.
  - Name the exact words used in the BOQ and in the Item Master if you know them.
  - Say what should NOT happen too ("but not for drain pipes").

  EXAMPLES (these are inside the comment, so they are NOT active; copy and adapt)
    - If a line says "cable laying" or "cable pulling" with no "supply", it is installation work only.
    - Core cutting of any size is always Lowside Installation, never supply.
    - For "thermostat" lines inside a BMS section, prefer the BMS thermostat records over the
      VRV remote controller records.
    - Drain pipe lines that do not state a diameter should be sent for review, not guessed.
-->

# Mapping logic

<!-- Write your statements below this line. -->

1. 13100 CFM / 32.67 TR / 6R/12FPI / 85 mm TSP - Floor mounted - with VRF ODU connectivity of 46 HP
when such descriptions are given , check their super parent descriptions and understand what item is it referring to. then consider these numbers and check for that item with the given measurements/ numbers and map. if more than one components/installtion , add it one below the other
2. In case of SITC, if item has supply and installation components together, then add that component, else individually add supply and installation
3. In case of long descriptions, use knowledge base to see which words of most importance and then match components accordingly.
4. short forms like GSS/ G S S/ G.S.S are all same, dont consider it different, so be a little linient with the case sensitiveness
5. prioritise words like 4-way, 2-way, 1-way, etc.. followed by the item, ex: 4-way cassette , panel-1 , panel 2
6. if dimensions are given in parent description, then look at super parent to check dimensions of WHICH ITEM
7. if in copy boq , description has few sentences marked in bold, prioritise them. 
8. 'Communication Cable with Conduit' -- sentences like these mean , installation and supply both
9. Consider the complete description hierarchy before marking an item as unmatched.
- Always examine the item's immediate parent, super parent and higher-level descriptions wherever available.
- A child description may contain only technical specifications, dimensions or numerical values without explicitly mentioning the component name.
- Use the higher-level descriptions to identify the actual equipment/component being referred to.
- Do not map an item based on its individual description alone when its parent hierarchy provides additional context.
- If the parent description identifies the equipment and the child description provides its specifications, combine both to determine the correct component.
10. Do not mark an item as unmatched due to minor differences in descriptions.
- Allow semantic matching rather than relying exclusively on exact text matches.
- If the source description and knowledge base description refer to the same component but use different wording, abbreviations or sentence structures, consider them equivalent.
- Accept technically equivalent descriptions even when the wording is different, provided the component identity and scope are consistent.
11. Match parent-level descriptions with multiple knowledge base components wherever applicable.
- A single BOQ description may represent multiple components or installation activities.
- If the description covers more than one identifiable component, map all applicable components.
- Add each mapped component in a separate row, one below the other.
- Do not restrict a BOQ description to a single mapped component when the actual scope includes multiple components.
- Ensure that no relevant supply, installation, accessory or associated component is overlooked.
12. Consider associated accessories and auxiliary components.
- Check whether the source description implicitly includes accessories, fittings, supports, fasteners, connectors, insulation, control wiring, drain piping or other associated materials.
- Use the knowledge base and the parent description to identify applicable components.
- Map these components wherever they are explicitly mentioned or reasonably established by the defined scope.
- Do not automatically add accessories that are not included in the source scope.
13. Handle quantity and unit variations intelligently.
- Sometimes the quantity and unit columns may be interchanged or incorrectly populated in the source BOQ.
- If the unit column contains a numerical value and the quantity column contains a recognizable unit of measurement, interpret the values intelligently.
- Do not classify such rows as missed or unmatched solely because of this interchange.
- Identify the correct unit and quantity wherever possible while preserving the original source information for reference.
14. Consider technical equivalence rather than requiring identical specifications.
- Specifications may be expressed differently across the source BOQ and knowledge base.
- Recognize equivalent representations, unit conversions and commonly used technical notations.
- For example, recognize equivalent capacity representations in TR and kW, provided the values are technically consistent.
- Do not reject a match because of formatting differences, decimal precision or unit representation.
- However, do not consider two components equivalent if their technical specifications indicate materially different equipment or configurations.
15. Use surrounding BOQ items as additional context.
- Examine the descriptions of preceding and succeeding items when the current item is ambiguous.
- Related items may help identify the equipment, location, installation scope or component category.
- Use the overall BOQ section and equipment grouping to understand the context.
- Do not interpret every BOQ row independently when the surrounding items provide useful information.
16. Do not unnecessarily split or duplicate mapped components.
- If the source description represents one combined component, map it as one component wherever an equivalent combined entry exists.
- Split it into separate components only when the knowledge base does not contain an appropriate combined entry or the source explicitly identifies separate scopes.
- Avoid mapping the same component multiple times simply because its name or specifications appear in different parts of the description.
17. Use intelligent fallback matching before marking anything unmatched.

Follow this sequence before classifying an item as unmatched:
1. Exact description match.
2. Normalized description match (ignoring case, punctuation, spaces and formatting).
3. Abbreviation and synonym-based match.
4. Technical specification-based match.
5. Parent and super-parent contextual match.
6. Semantic and industry-terminology-based match.
7. Multi-component mapping based on the complete scope.
