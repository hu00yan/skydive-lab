# The 36-step frozen-snapshot benchmark

Snapshot `2026-12-23T16:16:33Z`; evaluated `2026-12-24T04:45:31Z`. All arms: basis `snapshot` (decision ran, nothing sent). Model load 2658 ms.

## Arm totals at the `visible` window

| arm | landed | wrong (grounded elsewhere) | declined | p50 ms | p95 ms | calls |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `pruner` | **15/36** | 1 | 20 | 0.2 | 0.2 | 0 |
| `ondevice` | **19/36** | 1 | 16 | 210.2 | 363.0 | 36 |
| `hybrid` | **31/36** | 1 | 4 | 133.8 | 222.0 | 20 |

## Prediction check (pre-registered before the run)

| arm | predicted visible | measured visible | predicted scroll (focus) | measured scroll (focus) |
| --- | ---: | ---: | ---: | ---: |
| `pruner` | 15/36 | **15/36** | 0/2 | 0/2 |
| `ondevice` | 18/36 | **19/36** | 2/2 | 0/2 |
| `hybrid` | 30/36 | **31/36** | 2/2 | 0/2 |

| family | arm | predicted | measured |
| --- | --- | ---: | ---: |
| semantic | `pruner` | 3 | 3 |
| semantic | `ondevice` | 17 | 17 |
| semantic | `hybrid` | 17 | 17 |
| relational | `pruner` | 12 | 12 |
| relational | `ondevice` | 0 | 1 |
| relational | `hybrid` | 12 | 13 |
| typing | `pruner` | 0 | 0 |
| typing | `ondevice` | 1 | 1 |
| typing | `hybrid` | 1 | 1 |
| scroll | `pruner` | 0 | 0 |
| scroll | `ondevice` | 0 | 0 |
| scroll | `hybrid` | 0 | 0 |

## By family (`visible`)

| family | n | pruner | on-device | hybrid |
| --- | ---: | ---: | ---: | ---: |
| semantic | 17 | 3 | 17 | 17 |
| typing | 1 | 0 | 1 | 1 |
| relational | 16 | 12 | 1 | 13 |
| scroll | 2 | 0 | 0 | 0 |
| original 9 | 9 | 3/9 | 6/9 | 9/9 |
| new 27 | 27 | 12/27 | 13/27 | 22/27 |

## Scroll steps on the full window tree (`focus`)

| arm | landed | p50 ms | calls |
| --- | ---: | ---: | ---: |
| `pruner` | 0/2 | 0.3 | 0 |
| `ondevice` | 0/2 | 223.0 | 2 |
| `hybrid` | 0/2 | 225.9 | 2 |

## Per-step results (`visible`)

| step | family | truth | pruner | on-device | hybrid |
| --- | --- | --- | --- | --- | --- |
| `te_focus` | semantic | editor:hello | — | ✅ | ✅ |
| `te_type` | typing | editor:hello | — | ✅ | ✅ |
| `te_second_checkbox` | relational | checkbox:italic | ✅ | — | ✅ |
| `te_leftmost_checkbox` | relational | checkbox:bold | ✅ | — | ✅ |
| `te_smallest_button` | relational | button:font size | ✅ | — | ✅ |
| `finder_file` | semantic | image:charlie.txt | — | ✅ | ✅ |
| `finder_back` | semantic | button:back | — | ✅ | ✅ |
| `finder_share` | semantic | button:Share | — | ✅ | ✅ |
| `finder_listview` | semantic | radio:list view | — | ✅ | ✅ |
| `te_strikethrough` | semantic | checkbox:strikethrough | ✅ | ✅ | ✅ |
| `te_text_color` | semantic | button:text color | — | ✅ | ✅ |
| `te_text_bg_color` | semantic | button:text background color | ✅ | ✅ | ✅ |
| `te_typeface` | semantic | popup:typeface | — | ✅ | ✅ |
| `te_rightmost_checkbox` | relational | checkbox:fully justify | ✅ | ❌ checkbox:align right (25.0 px) | ✅ |
| `te_third_checkbox` | relational | checkbox:underline | ✅ | — | ✅ |
| `te_second_checkbox_right` | relational | checkbox:align right | ❌ checkbox:italic (394.0 px) | — | ❌ checkbox:italic (394.0 px) |
| `te_second_align_left` | relational | checkbox:align center | — | ✅ | ✅ |
| `te_smallest_popup` | relational | popup:line spacing | — | — | — |
| `finder_alpha` | semantic | image:alpha.txt | — | ✅ | ✅ |
| `finder_bravo` | semantic | image:bravo.txt | — | ✅ | ✅ |
| `finder_forward` | semantic | button:forward | — | ✅ | ✅ |
| `finder_columnview` | semantic | radio:column view | — | ✅ | ✅ |
| `finder_group` | semantic | menubutton:Group | — | ✅ | ✅ |
| `finder_search` | semantic | button:Search | ✅ | ✅ | ✅ |
| `finder_googledrive` | semantic | text:Google Drive | — | ✅ | ✅ |
| `finder_path_tmp` | semantic | text:tmp | — | ✅ | ✅ |
| `finder_leftmost_button` | relational | button:back | ✅ | — | ✅ |
| `finder_rightmost_button` | relational | button:Search | ✅ | — | ✅ |
| `finder_second_button` | relational | button:forward | ✅ | — | ✅ |
| `finder_largest_button` | relational | button:Edit Tags | ✅ | — | ✅ |
| `finder_leftmost_radio` | relational | radio:icon view | ✅ | — | ✅ |
| `finder_rightmost_radio` | relational | radio:gallery view | ✅ | — | ✅ |
| `finder_second_radio` | relational | radio:list view | ✅ | — | ✅ |
| `finder_second_file` | relational | image:bravo.txt | — | — | — |
| `finder_bluetag` | scroll | text:Blue | — | — | — |
| `finder_orbstack` | scroll | text:OrbStack | — | — | — |

## Excluded candidates (ambiguous, not guessed)

| candidate | why | matching nodes |
| --- | --- | --- |
| `te_largest_checkbox` | tie | checkbox:bold, checkbox:italic, checkbox:underline, checkbox:strikethrough, checkbox:align left, checkbox:align center, checkbox:align right, checkbox:fully justify |
| `te_widest_popup` | tie | popup:typeface, popup:style, popup:line spacing |
| `te_font_size_unqualified` | two labels share 'font size' (combo and button) | combo:font size, button:font size |
| `finder_recents` | two sidebar rows share the label 'Recents' | text:Recents, text:Recents |
| `finder_airdrop` | two sidebar rows share the label 'AirDrop' | text:AirDrop, text:AirDrop |
| `finder_iconview_unqualified` | a list and a radio both carry 'icon view' | list:icon view, radio:icon view |
