// Copies pinned front-end libraries from node_modules into static/ so Django
// serves them locally (no CDN: the CRM runs on an offline network).
import { copyFileSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";

const files = [
  ["node_modules/htmx.org/dist/htmx.min.js", "static/vendor/htmx.min.js"],
  ["node_modules/alpinejs/dist/cdn.min.js", "static/vendor/alpine.min.js"],
];

mkdirSync("static/vendor", { recursive: true });
for (const [from, to] of files) {
  copyFileSync(from, to);
  console.log(`copied ${from} -> ${to}`);
}

// Tabler outline icons, only the ones the templates use: `{% icon "name" %}`
// (apps/ui/templatetags/ui.py) inlines them. Add a name here before using it.
const icons = [
  "book", // textbooks
  "books", // reference data
  "building", // branches
  "calendar-event", // room bookings
  "cash", // debtors
  "calendar-week", // schedule
  "chart-bar",
  "chevron-left",
  "chevron-right",
  "circle-check", // success message
  "alert-triangle", // warning message
  "alert-circle", // error message
  "info-circle", // info message
  "inbox", // empty state
  "clipboard-list", // applications (waitlist)
  "compass", // directions
  "dots", // a column's actions menu (attendance sheet)
  "door", // rooms
  "id-badge-2", // staff
  "layout-grid", // schedule grid
  "layout-kanban", // applications board
  "history", // audit log
  "home", // home page
  "list-check", // catch-ups list
  "logout",
  "layout-sidebar-left-collapse", // fold the menu to icons
  "layout-sidebar-left-expand",
  "menu-2", // header sections on a phone
  "pencil", // edit a schedule block
  "plus", // book an empty schedule cell
  "printer", // print button
  "receipt", // payments
  "receipt-2",
  "rotate-clockwise", // catch-ups (retakes)
  "school", // product mark
  "search", // quick search (Ctrl+K)
  "stairs", // levels
  "trash", // archived records
  "users", // students
  "users-group", // groups
  "x", // close the header menu on a phone
];

// The tag sets size, class and aria attributes itself, so the copies keep only
// the drawing: no width/height/class, no blank lines.
rmSync("static/icons", { recursive: true, force: true });
mkdirSync("static/icons", { recursive: true });
for (const name of icons) {
  const svg = readFileSync(`node_modules/@tabler/icons/icons/outline/${name}.svg`, "utf8")
    .replace(/\s+(width|height|class)="[^"]*"/g, "")
    .replace(/<path stroke="none" d="M0 0h24v24H0z" fill="none" \/>/, "")
    .replace(/\s*\n\s*/g, " ")
    .replace(/>\s+</g, "><")
    .replace(/\s+>/g, ">")
    .trim();
  writeFileSync(`static/icons/${name}.svg`, `${svg}\n`);
}
console.log(`copied ${icons.length} Tabler icons -> static/icons`);
