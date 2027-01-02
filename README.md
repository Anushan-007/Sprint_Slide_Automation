# Sprint Slides

Azure DevOps sprint data -> unga PowerPoint template -> ready sprint review deck.

## Start (Windows)
1. Python 3.10+ install pannunga (python.org).
2. Zip-ai extract panni `demo.bat` double-click: token illama sample data-la try pannalam.
3. Real data-ku `run.bat`. Browser-la http://127.0.0.1:5077 open aagum.

## Token
Azure DevOps > User settings > Personal access tokens > New Token > Custom defined:
**Work Items: Read, Code: Read, Project and Team: Read** (Project and Team "Show all scopes"-la irukkum). Write scope kudukka vendam.
Token app memory-la mattum irukkum; save aagathu. Chat, email, code-la podatheenga.

## Template
Munthina sprint-la neenga **kaiyala mudichcha deck**-ai template-a vaikkaanum. App ethaiyum varaiyaathu; irukkira table row, bullet, picture frame, metrics box-kulla text mattum maaththum. Title, colour, font, position maaraathu.

### Template folder
Project root-la `template/` folder create pannunga. Antha folder-la oru `.pptx` file vaikkanum (lock file `~$...` ignore aagum).

```
sprint-slides/
  template/
    my-last-sprint.pptx   ← ithai mattum vaikkanum
  app.py
  ...
```

- **Multiple files** koodaathu — app rendu file iruntha generate pannaamal error-a solluvaadu. Patha oru file mattum vaikkanum.
- **Replace**: patha file-ai delete panni new file vaikkanum. Restart thaevai illai — next Generate-la new file use aagum.
- **Download**: bottom bar-la "Download template" link irukkum.
- App template folder-ai write, rename or delete panni sollaathu.

Custom folder vendum-na `SPRINT_SLIDES_TEMPLATE_DIR` env var set pannunga.

- Idam pathalaina antha slide-e thirumba varum (title-la 1/2 podaathu).
- Oru section-la onnum illaina slide **hide** aagum, delete aagaathu.
- Template-la illaatha section add aagaathu.

Slide title vachu section kandupidikkum: Sprint Goal, Planned, Demonstration, Known Issues, Challenges, Metrics, Bugs, PR Pending, Next Steps.
Cover labels: `Sprint Number:`, `Date:`, `Presented By:`, `START:`, `END:`.

## Data enga irunthu varuthu
| Slide | Source |
|---|---|
| Planned work | Assigned stories + tasks. Client code mattum vera-na ore row. Closed = Completed; active PR irunthaal PR Pending |
| Demo | Work item attachments/description + PR description/comments screenshots |
| Metrics | Hours irukkura field-ai app kandupidikkum (Completed Work, custom Actual Hours, illaina Original Estimate); "Hours from"-la maaththalam. Column: discipline/activity field; illaina title vachu guess |
| Bugs | Title-la client code (SQLD) iruntha antha client slide; illaina Bugs / Tasks - Assigned |
| PR pending | "PR project"-la selected members-oda active PRs. "Group by"-la target branch, repo, review status or developer choose pannalam |
| Known issues / Challenges | Tags `Known Issue`, `Limitation`, `Challenge`, `Blocked` |
| Next steps | **Proposed** (or New) state-la irukkura ellaam thaana varum. Active items list-la untick-a irukkum. Team lead edit pannalam |
| Sprint goals | Planned work-la ticked rows vachu app summarise panni kuddukkum. "Rebuild" button-la manual-aa edit pannalaam |

Settings (token illai) `data` folder-la irukkum. Generated deck disk-la save aagathu — generate pannum pothe browser download pannum. Template `template/` folder-la irukkum.

## External work project (Change 1)
Rendu project-la work nadakkum teams-ku (e.g., main project "Demo" + shared delivery project "OPTIMO"):

1. Settings-la **External work project** field-la OPTIMO project name enter pannunga.
2. OPTIMO-la oru **DEV Owner** (identity type) custom field irukkanum — antha field-la main team member-oda name/email irukka vendum.
3. External project-la DEV Owner set aana Tasks + Bugs sprint-ku qualify aana eppave main project planned work-oda merge aagum.
4. Deduplication: main project item oru external item-ai link pannirundha, external one hide aagum (main one mattum tharum).
5. **Count hours on external items** checkbox: by default external item hours count aagathu. Tick pannina Metrics-la serthukollum.

Qualification rules (any one):
- External item iteration, sprint dates-oda overlap aaganum (rule 1).
- State change sprint period-la nadanthirukkanam — full last day included (rule 2).
- Currently Active (or InProgress) and iteration-ku dates illai (rule 3a).
- Currently Active and selected sprint is current or most recently ended (sprint end-ku 7 naal varaikum) (rule 3b).

App reads InProgress state names from the external project automatically (state_categories API); 'Doing', 'In Flight' pola custom states-um recognize aagum. Standard fallback: 'Active', 'In Progress'.

## PR Group by (Change 2)
PR Pending slide-la **Group by** dropdown: target branch (default), repository, review status, or developer — reloading illama switch pannalam.

Each PR-la **Age** (days since creation) data irukkum — UI-la kaatu, slide-la write aagaathu.

## Sprint goals (Change 3)
Planned work ticked rows vachu app-e themes kandupidichu 6 goals-ku summarise panni kuddukkum. **Rebuild** click pannina fresh-aa calculate panni kuddukkum; neenga manually edit pannina adhai maathama save aagum.

## Tests
`pip install pytest` then `python -m pytest tests`
