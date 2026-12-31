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
Munthina sprint-la neenga **kaiyala mudichcha deck**-ai template-a kudunga. App ethaiyum varaiyaathu; irukkira table row, bullet, picture frame, metrics box-kulla text mattum maaththum. Title, colour, font, position maaraathu.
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
| PR pending | "PR project" (OPTIMO)-la selected members-oda active PRs, target branch + repo vaariyaa |
| Known issues / Challenges | Tags `Known Issue`, `Limitation`, `Challenge`, `Blocked` |
| Next steps | **Proposed** (or New) state-la irukkura ellaam thaana varum. Active items list-la untick-a irukkum. Team lead edit pannalam |

Template, settings (token illai) and generated decks `data` folder-la irukkum.

## Tests
`pip install pytest` then `python -m pytest tests`
