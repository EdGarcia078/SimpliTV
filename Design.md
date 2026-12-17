# SimpliTV interface design

This guide defines the intended design for Administration, the player, Account, sign-in and password changes in the browser and installed PWA. Apply it to new components and future revisions. The [reference cases](#reference-cases) record differences observed in the reviewed version.

## Appearance and color

**Preferences → Appearance** defines the installation's visual identity. The palette includes the background, panels and accent. **Text colors** defaults to **Automatic**. Selecting **Manual** shows the primary and secondary text selectors with their previous values. Returning to Automatic hides the fields and retains those values. The same palette should look consistent in the preview, after saving, on another page and after a live appearance update. Preserve the active section, focus, form values and playback state.

| Role | Surface or element | Rule |
| --- | --- | --- |
| App background | Page, area behind cards and Account frame | Use the configured background. The header and navigation can sit directly on it. |
| Panel surface | Cards, tables, forms in cards, dialogs and custom menus | Use the panel color. If it matches the page, use spacing and a visible border where needed. |
| Field surface | Inputs, text areas, closed selects and search fields | Derive from the containing surface. Use the panel color for fields on the page background. Within a panel, a visible border can distinguish a field that shares the same fill. |
| Interactive surface | Hovered row, secondary button, focused option and selection | Derive from the component's actual background. Start with an 8% mix of readable text color for neutral hover. For selection, start with 12% accent and include a visible marker. |
| Primary text | Headings, labels, values, names, actions and required information | Resolve the color against its actual background, including group names and permitted channels. |
| Secondary text | Descriptions, help, examples, dates and metadata | Resolve the color against the actual background. If contrast fallback makes both text colors the same, preserve hierarchy with size, weight and position. |
| Accent | Primary action, link, active tab, selection, progress and focus | Use the configured accent where it stands out. Adjust the variant or add a contrasting cue where necessary. |
| Text on accent fill | Label and icon on a primary button or solid selection | Resolve the color against the fill in each state. Check contrast again when hover or press changes the fill. |
| Border and focus | Field boundary, divider and keyboard outline | Derive from the adjacent background. Decorative dividers can be subtle. Essential boundaries and indicators must remain visible. |

### Contrast and fallback

1. Identify the visible background for each state. Composite any translucent surface against what is behind it before measuring contrast.
2. In automatic mode, test the role's base color and fall back to black or white, whichever gives higher contrast. In manual mode, apply the chosen primary and secondary text colors to each surface. Show a note by those selectors that custom colors can make text harder to read.
3. Use **4.5:1 minimum for text**, including headings, field values, instructions, menu options, statuses, button labels and meaningful placeholders. Manual color overrides are the exception for the two configurable roles. Use **3:1 for essential visual components and states**, including borders and focus indicators, against the relevant adjacent color. Explain why a disabled control is unavailable when that information matters. [WCAG 2.2, contrast and non-text contrast](https://www.w3.org/TR/WCAG22/#contrast-minimum)
4. If the accent matches the background, it can remain in fills that help preserve visual identity. Add a contrasting outline, underline or selection marker. Small accent text needs a variant that reaches 4.5:1. Use a visible focus outline of at least 2 px with an offset where there is space, and keep it in view. [WCAG 2.2, focus visibility](https://www.w3.org/TR/WCAG22/#focus-visible)
5. Apply the same criteria at rest, on hover, on press, on focus, when selected and in error. The selection marker stays visible when a selected row is hovered. An invalid focused field shows both the error and the keyboard focus indicator.

### Semantic states

Resolve text or icon, fill and border against the local surface. Darker text usually works on light tints, and lighter text on dark tints. If a semantic color has low contrast, adjust it or use readable text alongside a colored indicator. The visible label should communicate meaning in grayscale. [WCAG 2.2, use of color](https://www.w3.org/TR/WCAG22/#use-of-color)

| Meaning | Treatment | Examples |
| --- | --- | --- |
| Success or operational state | Adapted green and a status label | Active, Changes saved |
| Danger or error | Adapted red and a label describing the action or problem | Delete, Could not load |
| Warning | Adapted amber and an explanation when action is required | Low disk space |
| Information, identity or neutral state | Neutral text and surface. An accent can indicate an action. | Admin role, Inactive, System up to date |

An ordinarily inactive account uses a neutral state. An incident, restriction or failure uses its corresponding semantic role. The name or role in the header identifies the signed-in account. The Active label in the users table communicates an operational state.

## Screen and panel structure

- **Administration.** Place identity and the panel name at the start of the header and place system update, Watch TV, the signed-in account and Sign out at the end. Follow the header with section navigation, then page content. A section header contains its title, a short description if it provides context, and the main action. Filters and view controls go above the table or list they affect.
- **Panels and cards.** Use one panel per task or related content group. Put the title and controls first, followed by help when needed, content, and status or save actions close to the relevant area. Align sibling panel edges. Separate subdivisions with spacing or dividers. A nested panel is appropriate for controls of its own, such as a collapsible processing profile. Start dropdowns closed. Use repeated cards with a primary value and secondary label for equivalent metrics.
- **Spacing and type.** Use the system typeface. Start with 4, 8, 12, 16, 24 and 32 px spacing. Allow 4–8 px between label and control, 8–12 px between related controls, and 24–32 px between sections. Use 16 px padding on mobile and 24 px in wide panels. Target 24 px for section headings, 18–20 px for panel headings, 16 px for body and inputs, and 14 px for help. Preserve heading order and test zoom.
- **Responsive layout.** On desktop, align titles and actions to opposite ends where they fit. Allow headers and tools to wrap. On mobile, place title and description first, the primary action next, then filters above content. Stack columns in document order. Avoid page-wide horizontal scrolling. Wide tables may scroll inside their containers with a visible cue when needed. [WCAG 2.2, meaningful sequence and reflow](https://www.w3.org/TR/WCAG22/#reflow)
- **Account, access and dialogs.** Account uses the page background as a frame around Profile, Channel preferences and Installed app appearance cards. Sign-in and password changes use a card with a title, form, status and primary action. A dialog needs a visible title, a labeled close control and a scrollable body where needed. Move focus to the title or first relevant control on open, and choose the safe action first in destructive confirmations. Return focus to the opener or its logical successor on close.
- **Player.** Provide enough contrast for overlay controls and text on light and dark video frames. Measure at the most transparent area behind each element. An Account card over video still follows the panel rules. Maintain visible focus and logical keyboard and remote navigation. Theme and language publication update presentation while preserving the video source.

| Area | Order within the section |
| --- | --- |
| Dashboard & Broadcast | Place the channel selector by the Broadcast heading and Skip episode at the end. At narrow widths, place the selector below the title and before channel actions. Keep status and Manage channel close to the broadcast card. Show live audience in that card and show only channels with viewers in the third card. |
| Users and Groups | Put title, any needed description and the creation action in the header. Put section-wide actions such as Account policies there. Keep actions on individual items in their row. |
| Media Library | Put the browser first, with its own heading, search and view toggle. Put metrics before results. On narrow screens, search and view controls precede the list. Below the browser, put the processing priority by its heading, then the compatibility and optimization panels. |
| Preferences → Appearance | Start with title and description, then identity and colors, preview and save actions. Put each reset beside its field and the overall reset with the form actions. On narrow screens, place preview after the fields and before the actions. |
| Preferences → Languages | Put the native selector below its label, with scope help, a Save language button and status near the form. List each language under its own name. Preserve focus, drafts and playback when applying a language. |

## Components

### Buttons, navigation and icons

| Component | Usage and states |
| --- | --- |
| Primary | Main action in a group, such as Create group or Save appearance. Use the accent fill and resolve text against it. Use one primary action per decision. |
| Secondary or outline | Supporting actions such as Edit, Update, Analyze MP4 or Sign out. Use a neutral or transparent surface with a readable label and locally derived hover and press states. |
| Destructive | Use the danger role and explicit text for actions such as Delete. The confirmation identifies the target, describes the consequence and offers Cancel. |
| Navigation and selection | The active section has a label and persistent line or marker. Group the Folders and Files buttons, with one active option and `aria-pressed` synchronized with the visual state. Make focus and selection simultaneously distinguishable. |

- Use short, specific action labels. Keep an unavailable control in place, with a reason when users need it to proceed. Show pending and completed states close to asynchronous controls and avoid unnecessary focus moves.
- Use monochrome icons that inherit `currentColor` for controls such as search, close, expand and delete. Icon-only buttons need accessible names and adequate hit areas. Aim for 44 × 44 px with space between primary touch actions and player controls.
- Use Lucide icons for meaningful navigation, actions or states. Serve the bundle from static assets and inherit color from the component. Hide decorative icons from assistive technology. Use explicit text for errors, warnings and destructive actions. Keep emojis out of the interface.

### Fields, selectors and forms

| Part | Rule |
| --- | --- |
| Label | Place above the field, link it with `label` where appropriate and use the container's primary text color. Keep units and requirements close to the label, as in “Duration (min)”. |
| Help | Use the local secondary text and associate the help with the field when it describes a format or limit. Place it close to the field. |
| Value and caret | Resolve primary text and a readable caret color over the field fill. Resolve adjacent units against the surface on which they appear. |
| Placeholder | Use a short example in secondary text resolved against the fill. Check browser opacity for contrast. “Search library” can also have a persistent linked label. |
| Border and focus | Keep the field boundary visible at rest when it is needed to identify the control. Hover may change border or fill. Focus adds its own visible outline. |
| Error | Show a specific message below the control with the appropriate error role, `aria-invalid` and an accessible association. Keep the entered value visible. |
| Read-only and disabled | Distinguish a consultable value from a temporarily unavailable control. Use a neutral surface and explain the reason when it affects the user's task. |

Native selects retain platform semantics and navigation. The closed control shares field fill, text, border and focus roles. Use a readable arrow and choose the native color scheme based on the field's luminance. Check the open menu, active and disabled options, and forced colors in each supported engine. Some browsers draw the menu outside the document. Accept the system rendering when it is readable. For a custom replacement, verify keyboard, screen reader, remote, focus, scrolling and dismissal.

### Tables and lists

- Match the table's surface to its panel. Provide legible headers with enough separation. Preserve `table`, `th` and `scope` where appropriate. Sortable headers announce the sort column and direction with `aria-sort`. Align text to the start and comparable numbers to the end. Format dates, durations and file sizes consistently.
- Use primary text for the item and values essential to the task, and secondary text for supporting dates or notes. Keep **Actions** in the last column. Let long names and lists wrap. If essential text is shortened, provide a way to read it with keyboard and touch.
- Use subtle dividers. Derive hover from the row surface while keeping content readable. Reserve the action cursor for actionable elements. Row controls keep their own focus indicators. An active selection has a persistent marker and accessible state.
- Show distinct loading, empty, no matches and error messages in the results area. Put Retry there for recoverable failures. Media Library lists and tables follow these rules.

## Reference cases

These cases describe the differences observed during the original code review.

| Case | Observed cause | Expected result |
| --- | --- | --- |
| Access Groups row hover | `.admin-table tbody tr:hover` used `--surface-hover` fixed at `#1b1e2a`. | The hovered row varies subtly from the table surface. Names, users, channels and actions remain legible. Leaving the row restores its normal appearance. |
| Dashboard & Broadcast channel selector | The global `select` rule forced dark rendering and fixed several states. `--select-text-main` and `--select-text-muted` used fixed dark fills. | The closed select matches other panel fields. The open menu, selected option, hover, focus and disabled states stay readable in Chromium and Firefox. Apply the same rule to the library priority selector. |
| Header and Users | `.user-badge`, `.badge-status` and `.btn-danger` used fixed semantic colors. The header used green for identity. | Identity looks neutral. Active and Delete use their semantic roles with readable colors in each state. Labels communicate the action or state independently of color. |
| Media Library Folders / Files | `.library-view-toggle .active` used the same fixed `--surface-hover` as tables. JavaScript switched the class by view. | Selection uses its local surface and a persistent marker. Content, visible state and accessible state update together. Search and view controls stay associated with the result area. |

## Integration and review

[appearance.py](app/services/appearance.py) computes the published theme. [client_assets.py](app/services/client_assets.py) injects it into initial HTML. [appearance-admin.js](app/static/js/appearance-admin.js) previews drafts, and [appearance-live.js](app/static/js/appearance-live.js) applies published changes. Components consume shared roles from [style.css](app/static/css/style.css). The admin page and its dynamic components are in [admin.html](app/static/admin.html) and [admin.js](app/static/js/admin.js).

The theme service computes text variables for the page and panel surfaces. Empty overrides use factory colors adjusted for contrast as needed. The preview uses the same computation and keeps drafts in the sample area until saved. Reuse existing shared variables for new components.

### Acceptance checks

| Test setting | Expected behavior |
| --- | --- |
| Factory theme | Hierarchy and interaction states remain recognizable. Check all four reference cases. |
| Light palette | Use background `#F4F4F5`, panels `#FFFFFF`, and accent `#2563EB`. Inspect rows, selects, borders, secondary text, and red and green states. |
| Mixed palettes | Use background `#F4F4F5` and panels `#1B1E2A`, then reverse them. Verify text and focus in the header, panels, fields and menus. |
| Matching colors | Set background, panel and accent to `#F4F4F5`. Check field boundaries, primary action, text, selection and focus. Test contrast fallback with text matching the background. |
| States and interaction | Check rest, hover, press, focus, selected, disabled, loading and error, including relevant combinations. Measure rendered contrast on composited surfaces. Test keyboard, touch and forced colors. |
| Layout | Check desktop, 320 CSS px wide screens and text at 200%. Verify reading and focus order, action placement, long labels and contained table scrolling. Test player controls on a TV browser with a remote. |
| Appearance and language | Check new navigation, a second open tab and saving or restoring settings. Use an open form or dialog and a playing video. Check focus, input values, scroll position and playback progress. |

Record which screens, states and palettes were checked, including browsers and devices. Record platform behavior still awaiting verification.
