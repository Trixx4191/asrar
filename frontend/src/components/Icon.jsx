// Symbols come from Phosphor Icons (MIT), bundled locally as React SVGs.
// Call sites name a symbol by what it shows ("trash", "folder_badge_plus");
// this table picks the Phosphor glyph for each name.
//
// The whole UI uses Phosphor's regular (outline) weight, as phosphoricons.com
// shows it. Older names ending in "_fill" asked for a solid symbol; they now
// draw the same outline. The few glyphs drawn at 10 to 15px inside small round
// buttons pass weight="bold" so their lines don't thin out to a hairline.
import {
  AlarmIcon, AppWindowIcon, ArrowBendDownRightIcon, ArrowClockwiseIcon, ArrowCounterClockwiseIcon,
  ArrowDownIcon, ArrowRightIcon, ArrowSquareOutIcon, ArrowUpIcon, ArrowUUpLeftIcon, ArrowsClockwiseIcon,
  ArticleIcon, BugIcon, CaretDownIcon, CaretLeftIcon, CaretRightIcon, CaretUpDownIcon, ChartBarIcon,
  ChatCircleIcon, ChatTextIcon, CheckCircleIcon, CheckIcon, ChecksIcon, CircleIcon, ClockIcon, CodeIcon,
  CopyIcon, CubeIcon, CursorClickIcon, DesktopIcon, DotsThreeIcon, DownloadSimpleIcon,
  EarIcon, ExportIcon, EyeIcon, FileArrowDownIcon, FileIcon, FileMagnifyingGlassIcon, FileTextIcon,
  FileZipIcon, FolderIcon, FolderPlusIcon, FunctionIcon, GaugeIcon, GearIcon, GitBranchIcon, GlobeIcon,
  HammerIcon, HandPalmIcon, HeartbeatIcon, HourglassIcon, ImageIcon, InfoIcon, LightbulbIcon,
  LightningIcon, LinkIcon, ListBulletsIcon, ListChecksIcon, LockIcon, MagicWandIcon, MagnifyingGlassIcon,
  MicrophoneIcon, MicrophoneSlashIcon, MinusCircleIcon, MinusIcon, MonitorPlayIcon, MoonIcon,
  NotePencilIcon, PackageIcon, PaintBrushIcon, PaperPlaneTiltIcon, PaperclipIcon, PencilSimpleIcon,
  PlayIcon, PlugsConnectedIcon, PlusIcon, PrinterIcon, PuzzlePieceIcon, SealCheckIcon, ShieldCheckIcon,
  ShieldCheckeredIcon, ShieldWarningIcon, SidebarSimpleIcon, SignOutIcon, SlidersHorizontalIcon,
  SparkleIcon, SpeakerHighIcon, SquareIcon, StopCircleIcon, StopIcon, StorefrontIcon, SunIcon,
  TerminalWindowIcon, TimerIcon, TrashIcon, UserCircleCheckIcon, UserCircleDashedIcon, UserCircleIcon,
  UserCircleMinusIcon, UserCirclePlusIcon, UserIcon, UsersIcon, WarningCircleIcon, WarningIcon, WaveformIcon,
  WifiSlashIcon, WrenchIcon, XCircleIcon, XIcon,
} from "@phosphor-icons/react";

// The UI's one weight (see above).
const WEIGHT = "regular";

// A glyph, or [glyph, true] to draw it mirrored left to right.
const ICONS = {
  alarm: AlarmIcon,
  ant: BugIcon,
  archivebox: FileZipIcon,
  arrow_2_circlepath: ArrowsClockwiseIcon,
  arrow_branch: GitBranchIcon,
  arrow_clockwise: ArrowClockwiseIcon,
  arrow_counterclockwise: ArrowCounterClockwiseIcon,
  arrow_down: ArrowDownIcon,
  arrow_down_circle: DownloadSimpleIcon,
  arrow_down_doc: FileArrowDownIcon,
  arrow_right: ArrowRightIcon,
  arrow_turn_down_right: ArrowBendDownRightIcon,
  arrow_up: ArrowUpIcon,
  arrow_up_right_square: ArrowSquareOutIcon,
  arrow_uturn_left: ArrowUUpLeftIcon,
  bolt: LightningIcon,
  bolt_horizontal: LightningIcon,
  bubble_left: ChatCircleIcon,
  chart_bar: ChartBarIcon,
  checkmark: CheckIcon,
  checkmark_alt: ChecksIcon,
  checkmark_circle: CheckCircleIcon,
  checkmark_seal: SealCheckIcon,
  checkmark_shield: ShieldCheckIcon,
  chevron_down: CaretDownIcon,
  chevron_left: CaretLeftIcon,
  chevron_left_slash_chevron_right: CodeIcon,
  chevron_right: CaretRightIcon,
  chevron_up_chevron_down: CaretUpDownIcon,
  circle: CircleIcon,
  clock: ClockIcon,
  cube: CubeIcon,
  cube_box: PackageIcon,
  cursor_rays: CursorClickIcon,
  desktopcomputer: DesktopIcon,
  doc: FileIcon,
  doc_on_doc: CopyIcon,
  doc_richtext: ArticleIcon,
  doc_text: FileTextIcon,
  doc_text_search: FileMagnifyingGlassIcon,
  ear: EarIcon,
  ellipsis: DotsThreeIcon,
  ellipsis_circle: DotsThreeIcon,
  exclamationmark_circle: WarningCircleIcon,
  exclamationmark_shield: ShieldWarningIcon,
  exclamationmark_triangle: WarningIcon,
  eye: EyeIcon,
  folder: FolderIcon,
  folder_badge_plus: FolderPlusIcon,
  function: FunctionIcon,
  gear_alt: GearIcon,
  globe: GlobeIcon,
  hammer: HammerIcon,
  hand_raised: HandPalmIcon,
  hourglass: HourglassIcon,
  info_circle: InfoIcon,
  lightbulb: LightbulbIcon,
  link: LinkIcon,
  list_bullet: ListBulletsIcon,
  list_bullet_below_rectangle: ListChecksIcon,
  lock: LockIcon,
  lock_shield: ShieldCheckeredIcon,
  macwindow: AppWindowIcon,
  mic: MicrophoneIcon,
  mic_slash: MicrophoneSlashIcon,
  minus: MinusIcon,
  minus_circle: MinusCircleIcon,
  moon: MoonIcon,
  paintbrush: PaintBrushIcon,
  paperclip: PaperclipIcon,
  paperplane: PaperPlaneTiltIcon,
  pencil: PencilSimpleIcon,
  person: UserIcon,
  person_2: UsersIcon,
  person_crop_circle: UserCircleIcon,
  person_crop_circle_badge_checkmark: UserCircleCheckIcon,
  person_crop_circle_badge_exclam: UserCircleDashedIcon,
  person_crop_circle_badge_minus: UserCircleMinusIcon,
  person_crop_circle_badge_plus: UserCirclePlusIcon,
  photo: ImageIcon,
  play: PlayIcon,
  play_rectangle: MonitorPlayIcon,
  plus: PlusIcon,
  printer: PrinterIcon,
  rectangle_3_offgrid: PlugsConnectedIcon,
  search: MagnifyingGlassIcon,
  shippingbox: StorefrontIcon,
  sidebar_left: SidebarSimpleIcon,
  sidebar_right: [SidebarSimpleIcon, true],
  slider_horizontal_3: SlidersHorizontalIcon,
  sparkles: SparkleIcon,
  speaker_2: SpeakerHighIcon,
  speedometer: GaugeIcon,
  square: SquareIcon,
  square_arrow_left: SignOutIcon,
  square_arrow_up: ExportIcon,
  square_pencil: NotePencilIcon,
  square_stack_3d_up: PuzzlePieceIcon,
  stop: StopIcon,
  stop_circle: StopCircleIcon,
  sun_max: SunIcon,
  terminal: TerminalWindowIcon,
  text_bubble: ChatTextIcon,
  timer: TimerIcon,
  trash: TrashIcon,
  wand_stars: MagicWandIcon,
  waveform: WaveformIcon,
  waveform_path_ecg: HeartbeatIcon,
  wifi_exclamationmark: WifiSlashIcon,
  wrench: WrenchIcon,
  xmark: XIcon,
  xmark_circle: XCircleIcon,
};

export default function Icon({ name, size, weight = WEIGHT, className = "", style, label }) {
  const entry = ICONS[name.replace(/_fill$/, "")];
  if (!entry) {
    if (import.meta.env.DEV) console.warn(`Icon: no Phosphor glyph for "${name}"`);
    return null;
  }
  const [Glyph, mirrored] = Array.isArray(entry) ? entry : [entry, false];
  return (
    <Glyph
      className={`icon${mirrored ? " icon-mirrored" : ""} ${className}`.trim()}
      size="1em"
      weight={weight}
      aria-hidden={label ? undefined : "true"}
      role={label ? "img" : undefined}
      aria-label={label}
      style={size ? { fontSize: size, ...style } : style}
    />
  );
}
