"""Palette and Qt widget styles for the MediaFlow desktop workspace."""

from string import Template


_DARK = {
    "canvas": "#171B1E", "surface": "#202529", "raised": "#292F33",
    "sidebar": "#15191C", "line": "#384045", "subtle": "#2C3337",
    "text": "#E7ECEB", "muted": "#9FAEAF", "disabled": "#778486",
    "hover": "#30383B", "scroll": "#536062", "danger": "#EDA7A5",
    "success": "#90CDA9", "warning": "#DABA84", "on_action": "#11221F",
}
_LIGHT = {
    "canvas": "#F3F5F4", "surface": "#FFFFFF", "raised": "#FAFBFA",
    "sidebar": "#EBEFED", "line": "#D1D9D6", "subtle": "#E2E7E4",
    "text": "#202A29", "muted": "#586963", "disabled": "#737F79",
    "hover": "#E9EFEB", "scroll": "#A9B7B0", "danger": "#A23D3A",
    "success": "#30694B", "warning": "#88581D", "on_action": "#FFFFFF",
}

# Existing accent names are stored in user configuration.
# Each tuple holds the accent and its low-contrast selection fill.
ACCENT_COLORS = {
    "Deep Space": (("#81C9BB", "#263D39"), ("#176B5F", "#DAEBE5")),
    "Orange": (("#E5B38F", "#44352D"), ("#874B23", "#F3E5D9")),
    "Red": (("#E5A4A4", "#443032"), ("#96434B", "#F3E2E3")),
    "Blue": (("#9EBDE6", "#2C394A"), ("#3B6091", "#DEE8F4")),
    "Violet": (("#BFAFE1", "#393347"), ("#725692", "#EAE3F0")),
    "Emerald": (("#9ECBA6", "#2C3D32"), ("#426C48", "#E0ECDD")),
}


def colors(is_dark, accent_name="Deep Space"):
    palette = (_DARK if is_dark else _LIGHT).copy()
    options = ACCENT_COLORS.get(accent_name, ACCENT_COLORS["Deep Space"])
    accent, selected = options[0 if is_dark else 1]
    palette.update(accent=accent, action=accent, selected=selected)
    return palette


def palette_roles(tokens):
    return {
        "window": tokens["canvas"], "window_text": tokens["text"], "base": tokens["surface"],
        "alt": tokens["raised"], "tip_base": tokens["raised"], "tip_text": tokens["text"],
        "text": tokens["text"], "button": tokens["raised"], "button_text": tokens["text"],
        "bright": tokens["accent"], "highlight": tokens["selected"],
        "highlight_text": tokens["text"], "link": tokens["accent"],
        "placeholder": tokens["muted"], "disabled_text": tokens["disabled"],
        "mid": tokens["line"], "midlight": tokens["subtle"], "dark": tokens["scroll"],
        "light": tokens["hover"],
    }


def stylesheet(tokens, font_family):
    return _STYLES.substitute(tokens, font_family=font_family)


_STYLES = Template("""
QWidget { color: $text; font-family: '$font_family'; }
QMainWindow, QDialog, QMessageBox { background: $canvas; }
QLabel:disabled, QCheckBox:disabled, QRadioButton:disabled { color: $disabled; }
QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; border: none; }
QSplitter::handle { background: $line; }
QSplitter::handle:hover { background: $accent; }
QToolTip { background: $raised; color: $text; border: 1px solid $line; border-radius: 5px; padding: 6px 9px; font-size: 12px; }

#sidebar { background: $sidebar; border-right: 1px solid $line; }
#headerBar { background: $canvas; border-bottom: 1px solid $line; }
#titleLabel { color: $text; font-size: 21px; font-weight: 650; }
#pageTitle { color: $text; font-size: 28px; font-weight: 600; }
#pageContext { color: $muted; font-size: 12px; }
#settingsTitle { color: $text; font-size: 20px; font-weight: 600; }
#settingsExample { color: $accent; background: $selected; padding: 7px; border-radius: 3px; }
#settingsTabs::tab { color: $muted; border: none; border-bottom: 2px solid $line;
    background: transparent; padding: 8px 5px; font-size: 12px; }
#settingsTabs::tab:hover { color: $text; background: $hover; }
#settingsTabs::tab:selected { color: $accent; border-bottom: 2px solid $accent; }
#subtitleLabel, #smartSidebarTitle, #sidebarToolHeader {
    color: $muted; font-size: 10px; font-weight: 600; }
#sidebarDivider { background: $line; max-height: 1px; border: none; }
#navCount { color: $muted; background: transparent; font-size: 11px; }
#sidebarToolHeader { padding-left: 10px; }
#libraryImportPanel, #dashboardMetric { background: $surface; border: 1px solid $line; border-radius: 4px; }
#libraryFieldLabel { color: $muted; font-size: 11px; }
#libraryMetricValue { color: $text; font-size: 12px; font-weight: 600; }
#libraryActionBar { background: $surface; border-top: 1px solid $line; }
#panelTitle { color: $text; font-size: 16px; font-weight: 600; }
#inspectorPlaceholder { background: $raised; color: $muted; font-size: 12px; border-radius: 3px; }
#navButton, #sidebarToolButton { background: transparent; border: 1px solid transparent;
    border-radius: 4px; color: $muted; text-align: left; padding: 7px 10px; font-size: 13px; }
#navButton:hover, #sidebarToolButton:hover { background: $hover; color: $text; }
#navButton[active="true"] { background: $selected; color: $accent; font-weight: 600; border-left: 3px solid $accent; padding-left: 7px; }
#navButton:focus, #sidebarToolButton:focus { border-color: $accent; }

QPushButton, QToolButton { color: $text; background: $raised; border: 1px solid $line;
    border-radius: 4px; padding: 5px 10px; font-size: 12px; font-weight: 500; }
QPushButton:hover, QToolButton:hover { background: $hover; border-color: $scroll; }
QPushButton:pressed, QToolButton:pressed { background: $selected; }
QPushButton:checked, QToolButton:checked { background: $selected; border-color: $accent; color: $accent; }
QPushButton:focus, QToolButton:focus { border-color: $accent; }
QPushButton:disabled, QToolButton:disabled { background: $canvas; color: $disabled; border-color: $subtle; }
#btnSelectFolder, #btnProcessAll, #headerAddFolder { background: $action; color: $on_action; border: 1px solid $action;
    font-weight: 600; padding: 6px 14px; }
#btnSelectFolder:hover, #btnProcessAll:hover, #headerAddFolder:hover { border-color: $text; }
#btnSelectFolder:focus, #btnProcessAll:focus, #headerAddFolder:focus { border-color: $text; }
#btnSelectFolder:pressed, #btnProcessAll:pressed, #headerAddFolder:pressed { background: $selected; color: $accent; }
#btnSelectFolder:disabled, #btnProcessAll:disabled { background: $subtle; border-color: $subtle; color: $disabled; }
#btnClearAll:hover, #btnDelete:hover, #btnSettingsRemove:hover { color: $danger; border-color: $danger; }
#btnGlobalMute, #btnSettingsToggle, #btnHelp, #btnCloseSettings, #btnClosePreview,
#btnAddSmartFolder, #btnSaveSearch, #btnClearVP, #btnClearIO, #btnClearAP, #btnClearPO,
#btnClearFF, #btnPlay, #btnMute { padding: 0px; }
#btnGlobalMute, #btnSettingsToggle, #btnHelp, #btnAddSmartFolder {
    background: transparent; border: 1px solid transparent; }
#btnGlobalMute:hover, #btnSettingsToggle:hover, #btnHelp:hover, #btnAddSmartFolder:hover {
    background: $hover; border: 1px solid $line; }
#btnGlobalMute:focus, #btnSettingsToggle:focus, #btnHelp:focus, #btnAddSmartFolder:focus {
    border-color: $accent; }
QPushButton[class="filter-chip"] { background: $selected; color: $accent; padding: 2px 7px; }
#filterResultCount, #folderPathLabel { color: $muted; font-size: 11px; }
#controlPanel, #filterPanel { background: transparent; border: none; }
#advancedFilterPanel, #statsPanel { background: $surface; border: 1px solid $line; border-radius: 5px; }
#statValue { color: $text; font-size: 19px; font-weight: 600; }
#statLabel { color: $muted; font-size: 11px; }
#vDivider { background: $line; border: none; max-width: 1px; margin: 4px 3px; }
#statusBar { background: $surface; border-top: 1px solid $line; }
#statusLabelReady { color: $muted; } #statusLabelWarning { color: $warning; } #statusLabelError { color: $danger; }
#previewPanel, #statsSidePanel, #settingsPanel { background: $surface; border: 1px solid $line; border-radius: 6px; }
#sidePanelStack { background: transparent; border: none; }
#thumbnailLabel { background: $raised; border: 1px solid $subtle; border-radius: 3px; }
#emptyTitle { color: $text; font-size: 24px; font-weight: 600; }
#emptySub, #emptySteps { color: $muted; font-size: 13px; }
#appPathLabel { color: $text; font-size: 12px; }
QLabel[heading="true"] { color: $muted; font-weight: 600; font-size: 12px; }

QLineEdit, QComboBox, QAbstractSpinBox, QTextEdit, QPlainTextEdit {
    background: $surface; color: $text; selection-background-color: $selected;
    selection-color: $text; border: 1px solid $line; border-radius: 4px; padding: 5px 7px; }
QComboBox { padding-right: 18px; }
QComboBox::drop-down { width: 18px; border: none; background: transparent; }
QAbstractSpinBox { padding-right: 15px; }
QLineEdit:focus, QComboBox:focus, QAbstractSpinBox:focus, QTextEdit:focus, QPlainTextEdit:focus { border-color: $accent; }
QLineEdit:disabled, QComboBox:disabled, QAbstractSpinBox:disabled { color: $disabled; background: $canvas; }
QComboBox QLineEdit, QAbstractSpinBox QLineEdit { background: transparent; border: none; padding: 0px; }
EditableCellLineEdit { background: transparent; border: 1px solid transparent; padding: 4px 6px; }
EditableCellLineEdit:hover { border-color: $line; }
EditableCellLineEdit:focus { background: $surface; border-color: $accent; }
QGroupBox { color: $text; font-size: 13px; font-weight: 600; background: $surface;
    border: 1px solid $line; border-radius: 5px; margin-top: 12px; padding: 15px 8px 8px 8px; }
QGroupBox::title { subcontrol-origin: margin; subcontrol-position: top left; left: 10px;
    padding: 0px 5px; background: $surface; color: $text; }
QMenu { color: $text; background: $surface; border: 1px solid $line; border-radius: 6px; padding: 4px; }
QMenu::item { padding: 6px 26px 6px 12px; border-radius: 4px; }
QMenu::item:selected { background: $selected; color: $accent; }
QMenu::item:disabled { color: $disabled; }
QMenu::indicator { width: 14px; height: 14px; margin-left: 4px; border-radius: 3px; border: 1px solid $line; background: $raised; }
QMenu::indicator:checked { background: $accent; border-color: $accent; }
QMenu::right-arrow { width: 10px; height: 10px; right: 8px; }
QMenu::separator { background: $line; height: 1px; margin: 4px 6px; }

QAbstractItemView { color: $text; background: $surface; alternate-background-color: $raised;
    selection-background-color: $selected; selection-color: $text; border: 1px solid $line; border-radius: 4px; }
QTableWidget { gridline-color: $subtle; font-size: 12px; }
QTableWidget::item { padding: 4px 7px; border-bottom: 1px solid $subtle; }
QTableWidget::item:hover, QTreeView::item:hover, QListView::item:hover { background: $hover; }
QTableWidget::item:selected, QTreeView::item:selected, QListView::item:selected { background: $selected; color: $text; }
QHeaderView, QTableCornerButton::section { background: $raised; border: none; }
QHeaderView::section { background: $raised; color: $muted; font-size: 11px; font-weight: 600;
    padding: 7px; border: none; border-bottom: 1px solid $line; border-right: 1px solid $subtle; }
QHeaderView::section:hover { background: $hover; color: $text; }
QListWidget#libraryGrid { background: $canvas; padding: 7px; }
QListWidget#libraryGrid::item { color: $text; background: $surface; border: 1px solid $line;
    border-radius: 4px; margin: 4px; padding: 7px; }
QListWidget#libraryGrid::item:hover { background: $raised; border-color: $scroll; }
QListWidget#libraryGrid::item:selected { background: $selected; border-color: $accent; color: $text; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: $scroll; min-height: 25px; border-radius: 3px; }
QScrollBar::handle:horizontal { background: $scroll; min-width: 25px; border-radius: 3px; }
QScrollBar::handle:hover { background: $muted; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0px; width: 0px; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QProgressBar { background: $raised; border: 1px solid $line; border-radius: 3px; text-align: center; }
QProgressBar::chunk { background: $accent; border-radius: 2px; }
QSlider::groove:horizontal { height: 4px; border-radius: 2px; background: $line; }
QSlider::sub-page:horizontal { background: $accent; border-radius: 2px; }
QSlider::handle:horizontal { background: $text; width: 10px; margin: -4px 0px; border-radius: 5px; }
QSlider::handle:horizontal:hover { background: $accent; }
QCheckBox::indicator, QRadioButton::indicator {
    width: 15px; height: 15px; background: $surface; border: 1px solid $line;
}
QCheckBox::indicator { border-radius: 3px; }
QRadioButton::indicator { border-radius: 8px; }
QCheckBox::indicator:hover, QRadioButton::indicator:hover { border-color: $accent; }
QCheckBox::indicator:checked, QRadioButton::indicator:checked {
    background: $accent; border-color: $accent;
}
QCheckBox::indicator:disabled, QRadioButton::indicator:disabled {
    background: $canvas; border-color: $subtle;
}
#inspectorMediaStage { background: $raised; border: 1px solid $subtle; border-radius: 6px; }
#inspectorTargetLabel { color: $muted; font-size: 10px; font-weight: 600; text-transform: uppercase; }
#headerCmdBtn { background: $surface; color: $muted; border: 1px solid $line; border-radius: 5px; padding: 5px 12px; font-size: 12px; text-align: left; }
#headerCmdBtn:hover { background: $raised; color: $text; border-color: $accent; }
#commandPalette { background: $surface; border: 1px solid $line; border-radius: 8px; }
#commandPaletteInput { background: $raised; color: $text; border: 1px solid $line; border-radius: 6px; padding: 9px 12px; font-size: 14px; }
#commandPaletteInput:focus { border-color: $accent; }
#commandPaletteList { background: transparent; border: none; outline: none; font-size: 13px; }
#commandPaletteList::item { padding: 8px 10px; border-radius: 5px; margin: 1px 0px; }
#commandPaletteList::item:selected { background: $selected; color: $accent; font-weight: 600; }
#viewerHudBar { background: $surface; border-top: 1px solid $line; }
#viewerHudMeta { color: $muted; font-size: 12px; font-weight: 500; }
#speedPillBtn { background: $raised; color: $accent; border: 1px solid $line; border-radius: 4px; padding: 0px 8px; font-size: 11px; font-weight: 600; }
#speedPillBtn:hover { border-color: $accent; background: $selected; }

#audioPlayerBar[sidebar="true"] {
    background: $surface; border: 1px solid $line; border-radius: 8px;
}
#audioPlayerBar[sidebar="true"] QLabel { background: transparent; }
#audioPlayerBar[sidebar="true"] QPushButton {
    background: transparent; border: 1px solid transparent; border-radius: 4px; padding: 0px;
}
#audioPlayerBar[sidebar="true"] QPushButton:hover {
    background: $hover; border-color: $line;
}
#audioPlayerBar[sidebar="true"] QPushButton#btnDockPlay {
    background: $accent; color: $on_action; border: none; border-radius: 16px;
}
#audioPlayerBar[sidebar="true"] QPushButton#btnDockPlay:hover {
    border: 1px solid $text;
}
#audioPlayerBar[sidebar="true"] #sidebarAudioTitle {
    color: $text; font-size: 12px; font-weight: 600;
}
#audioPlayerBar[sidebar="true"] #sidebarAudioSubtitle {
    color: $muted; font-size: 10px;
}
#audioPlayerBar[sidebar="true"] #sidebarAudioTime {
    color: $muted; font-size: 10px; font-family: monospace;
}
#namingTypeBadge {
    color: $accent; background: $selected; border-radius: 3px; padding: 2px 6px; font-size: 11px; font-weight: 600;
}
""")
