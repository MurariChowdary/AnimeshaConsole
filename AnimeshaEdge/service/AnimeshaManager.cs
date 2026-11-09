// Animesha Manager -- the small Windows app for an edge PC: install and control
// the Animesha Edge Server Windows service, and set up the site.
//
//   Service        status at a glance; Install / Uninstall / Start / Stop / Restart;
//                  open the console, the logs, the service log
//   Site           site name, opening hours, the console password
//   Stock2Track    server, device id and key, what is synced
//   Remote access  the hosted console (cPanel): address, site id, key
//
// It opens without Administrator. Anything that changes the service asks
// Windows for Administrator (the UAC prompt) and carries on in a new window.
// Settings go through `python -m src.edge_settings` -- the same masking and
// password hashing as the web console -- and a running service picks them up
// by itself. Installing runs start.ps1 install-service, so there is one
// install procedure whether it is started from here or from PowerShell.
//
// Built like the service host (AnimeshaService.cs): compiled on the PC by the
// C# compiler every Windows 10/11 has, by `start.cmd manager`. C# 5.

using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Security.Principal;
using System.ServiceProcess;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: System.Reflection.AssemblyTitle("Animesha Manager")]
[assembly: System.Reflection.AssemblyProduct("Animesha")]

namespace Animesha
{
    public class ManagerForm : Form
    {
        const string ServiceName = "AnimeshaEdge";
        const string ServiceDisplay = "Animesha Edge Server";
        const string ConsoleUrl = "http://localhost:8800/";
        const string Mask = "••••••••";

        static readonly Color Brand = Color.FromArgb(79, 70, 229);
        static readonly Color Ok = Color.FromArgb(22, 163, 74);
        static readonly Color Warn = Color.FromArgb(217, 119, 6);
        static readonly Color Bad = Color.FromArgb(220, 38, 38);
        static readonly Color Muted = Color.FromArgb(100, 116, 139);
        static readonly Color Ink = Color.FromArgb(15, 23, 42);
        static readonly Color Surface = Color.FromArgb(244, 246, 250);

        readonly string root;
        readonly string python;
        readonly JavaScriptSerializer json = new JavaScriptSerializer();

        TabControl tabs;
        Label statusDot, statusTitle, statusDetail, consoleLine, runLine, adminNote, relayLine;
        Button installBtn, uninstallBtn, startBtn, stopBtn, restartBtn;
        TextBox output;
        TextBox siteName, openTime, closeTime, pwd, pwd2;
        CheckBox s2tOn, goods, visitors, attendance, relayOn;
        TextBox s2tUrl, s2tDevice, s2tKey, relayUrl, relaySite, relayKey;
        Label pwdState, settingsNote;
        Button saveBtn;
        Dictionary<string, string> original = new Dictionary<string, string>();
        System.Windows.Forms.Timer timer;
        int refreshing;
        volatile bool busy;

        public ManagerForm()
        {
            root = Path.GetFullPath(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, ".."));
            python = Path.Combine(root, ".venv", "Scripts", "python.exe");

            Text = "Animesha Manager";
            Font = new Font("Segoe UI", 9.75f);
            AutoScaleMode = AutoScaleMode.Dpi;
            ClientSize = new Size(780, 640);
            MinimumSize = new Size(700, 560);
            BackColor = Surface;
            StartPosition = FormStartPosition.CenterScreen;
            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch (Exception) { }

            tabs = new TabControl();
            tabs.Dock = DockStyle.Fill;
            tabs.Padding = new Point(14, 6);
            tabs.TabPages.Add(ServicePage());
            tabs.TabPages.Add(SitePage());
            tabs.TabPages.Add(S2tPage());
            tabs.TabPages.Add(RemotePage());
            tabs.SelectedIndexChanged += delegate { saveBtn.Visible = tabs.SelectedIndex > 0; };

            Panel body = new Panel();
            body.Dock = DockStyle.Fill;
            body.Padding = new Padding(14, 8, 14, 0);
            body.Controls.Add(tabs);

            Controls.Add(body);
            Controls.Add(Footer());
            Controls.Add(Header());

            timer = new System.Windows.Forms.Timer();
            timer.Interval = 3000;
            timer.Tick += delegate { RefreshStatus(); };
            Load += delegate { LoadSettings(); RefreshStatus(); timer.Start(); };
        }

        // ------------------------------------------------------------ layout

        Control Header()
        {
            Panel header = new Panel();
            header.Dock = DockStyle.Top;
            header.Height = 76;
            header.BackColor = Color.White;
            header.Padding = new Padding(18, 12, 18, 12);

            PictureBox logo = new PictureBox();
            logo.Size = new Size(50, 50);
            logo.Location = new Point(18, 13);
            logo.SizeMode = PictureBoxSizeMode.Zoom;
            string png = Path.Combine(root, "assets", "animesha.png");
            if (File.Exists(png)) logo.Image = Image.FromFile(png);
            header.Controls.Add(logo);

            Label title = new Label();
            title.Text = "Animesha Edge Server";
            title.Font = new Font("Segoe UI Semibold", 14f);
            title.ForeColor = Ink;
            title.AutoSize = true;
            title.Location = new Point(78, 12);
            header.Controls.Add(title);

            Label sub = new Label();
            sub.Text = "Cameras, the site console, Stock2Track sync and remote access on this PC";
            sub.ForeColor = Muted;
            sub.AutoSize = true;
            sub.Location = new Point(80, 44);
            header.Controls.Add(sub);

            Panel line = new Panel();
            line.Dock = DockStyle.Bottom;
            line.Height = 1;
            line.BackColor = Color.FromArgb(227, 232, 239);
            header.Controls.Add(line);
            return header;
        }

        Control Footer()
        {
            Panel footer = new Panel();
            footer.Dock = DockStyle.Bottom;
            footer.Height = 54;
            footer.Padding = new Padding(14, 10, 14, 10);

            // The Fill control first: WinForms docks the first-added control last.
            settingsNote = new Label();
            settingsNote.Dock = DockStyle.Fill;
            settingsNote.ForeColor = Muted;
            settingsNote.TextAlign = ContentAlignment.MiddleLeft;
            footer.Controls.Add(settingsNote);

            saveBtn = PrimaryButton("Save settings");
            saveBtn.Dock = DockStyle.Right;
            saveBtn.Width = 140;
            saveBtn.Margin = Padding.Empty;
            saveBtn.Visible = false;
            saveBtn.Click += delegate { SaveSettings(); };
            footer.Controls.Add(saveBtn);
            return footer;
        }

        TabPage ServicePage()
        {
            TabPage page = Page("Service");
            TableLayoutPanel grid = Grid(1);
            grid.AutoScroll = false;
            grid.RowCount = 5;
            grid.RowStyles.Add(new RowStyle(SizeType.Absolute, 132f));   // status card
            grid.RowStyles.Add(new RowStyle(SizeType.AutoSize));         // service buttons
            grid.RowStyles.Add(new RowStyle(SizeType.AutoSize));         // links
            grid.RowStyles.Add(new RowStyle(SizeType.AutoSize));         // admin note
            grid.RowStyles.Add(new RowStyle(SizeType.Percent, 100f));    // output

            Panel card = Card();
            card.Height = 128;
            statusDot = new Label();
            statusDot.Size = new Size(14, 14);
            statusDot.Location = new Point(16, 22);
            statusDot.BackColor = Muted;
            card.Controls.Add(statusDot);
            statusTitle = new Label();
            statusTitle.Font = new Font("Segoe UI Semibold", 13f);
            statusTitle.AutoSize = true;
            statusTitle.Location = new Point(38, 14);
            statusTitle.Text = "Checking...";
            card.Controls.Add(statusTitle);
            statusDetail = MutedLabel(new Point(40, 46));
            card.Controls.Add(statusDetail);
            consoleLine = MutedLabel(new Point(40, 70));
            card.Controls.Add(consoleLine);
            runLine = MutedLabel(new Point(40, 94));
            card.Controls.Add(runLine);
            grid.Controls.Add(card);

            FlowLayoutPanel actions = Flow();
            installBtn = PrimaryButton("Install service");
            installBtn.Click += delegate { Elevated("install"); };
            startBtn = PlainButton("Start");
            startBtn.Click += delegate { Elevated("start"); };
            stopBtn = PlainButton("Stop");
            stopBtn.Click += delegate { Elevated("stop"); };
            restartBtn = PlainButton("Restart");
            restartBtn.Click += delegate { Elevated("restart"); };
            uninstallBtn = PlainButton("Uninstall");
            uninstallBtn.ForeColor = Bad;
            uninstallBtn.Click += delegate { Elevated("uninstall"); };
            actions.Controls.AddRange(new Control[] { installBtn, startBtn, stopBtn, restartBtn, uninstallBtn });
            grid.Controls.Add(actions);

            FlowLayoutPanel links = Flow();
            Button open = PlainButton("Open console");
            open.Click += delegate { Shell(ConsoleUrl); };
            Button logs = PlainButton("Logs folder");
            logs.Click += delegate { Directory.CreateDirectory(Path.Combine(root, "data", "logs")); Shell(Path.Combine(root, "data", "logs")); };
            Button tail = PlainButton("Show service log");
            tail.Click += delegate { ShowLog(); };
            links.Controls.AddRange(new Control[] { open, logs, tail });
            grid.Controls.Add(links);

            adminNote = MutedLabel(Point.Empty);
            adminNote.Margin = new Padding(2, 0, 0, 6);
            adminNote.Text = IsAdmin() ? "Running as Administrator."
                : "Install, Start, Stop, Restart and Uninstall ask Windows for Administrator.";
            grid.Controls.Add(adminNote);

            output = new TextBox();
            output.Multiline = true;
            output.ReadOnly = true;
            output.ScrollBars = ScrollBars.Vertical;
            output.Font = new Font("Consolas", 9f);
            output.BackColor = Color.White;
            output.Dock = DockStyle.Fill;
            output.WordWrap = true;
            grid.Controls.Add(output);
            page.Controls.Add(grid);
            return page;
        }

        TabPage SitePage()
        {
            TabPage page = Page("Site");
            TableLayoutPanel grid = Grid(2);
            siteName = Field(grid, "Site name", "e.g. Gayathri - MG Road");
            openTime = Field(grid, "Opens (HH:MM)", "09:00");
            closeTime = Field(grid, "Closes (HH:MM)", "21:00");
            Section(grid, "Console password");
            pwdState = MutedLabel(Point.Empty);
            grid.Controls.Add(pwdState);
            grid.SetColumnSpan(pwdState, 2);
            pwd = Field(grid, "New password", "leave blank to keep it");
            pwd.UseSystemPasswordChar = true;
            pwd2 = Field(grid, "Repeat", "");
            pwd2.UseSystemPasswordChar = true;
            Filler(grid);
            page.Controls.Add(grid);
            return page;
        }

        TabPage S2tPage()
        {
            TabPage page = Page("Stock2Track");
            TableLayoutPanel grid = Grid(2);
            s2tOn = Check(grid, "Sync to Stock2Track (people in/out and the streams below)");
            s2tUrl = Field(grid, "Server URL", "https://.../api/footfall");
            s2tDevice = Field(grid, "Device ID", "ANIMESHA-PC-01");
            s2tKey = Field(grid, "Device key", "issued by Stock2Track");
            s2tKey.UseSystemPasswordChar = true;
            Section(grid, "What is sent (never faces, pictures or shoppers' names)");
            goods = Check(grid, "Goods deliveries counted on the belt");
            visitors = Check(grid, "Daily unique-visitor count");
            attendance = Check(grid, "Staff attendance (names) -- also needs \"Accept staff attendance\" in Stock2Track");
            Filler(grid);
            page.Controls.Add(grid);
            return page;
        }

        TabPage RemotePage()
        {
            TabPage page = Page("Remote access");
            TableLayoutPanel grid = Grid(2);
            Label intro = MutedLabel(Point.Empty);
            intro.MaximumSize = new Size(700, 0);
            intro.Text = "Use this site from anywhere through your hosted Animesha console (cPanel). This PC only makes "
                + "outgoing HTTPS connections to it; nothing is opened on the shop's router. The address, site ID and key "
                + "come from the hosted console's Sites page.";
            intro.Margin = new Padding(2, 4, 0, 10);
            grid.Controls.Add(intro);
            grid.SetColumnSpan(intro, 2);
            relayOn = Check(grid, "Allow remote access through the hosted console");
            relayUrl = Field(grid, "Hosted console address", "https://yourdomain.com/animesha");
            relaySite = Field(grid, "Site ID", "mg-road");
            relayKey = Field(grid, "Site key", "shown once when the site was added");
            relayKey.UseSystemPasswordChar = true;
            Section(grid, "Connection");
            relayLine = MutedLabel(Point.Empty);
            relayLine.MaximumSize = new Size(700, 0);
            grid.Controls.Add(relayLine);
            grid.SetColumnSpan(relayLine, 2);
            Filler(grid);
            page.Controls.Add(grid);
            return page;
        }

        // ------------------------------------------------------------ small builders

        static TabPage Page(string text)
        {
            TabPage page = new TabPage(text);
            page.BackColor = Color.White;
            page.Padding = new Padding(14);
            return page;
        }

        static TableLayoutPanel Grid(int columns)
        {
            TableLayoutPanel grid = new TableLayoutPanel();
            grid.Dock = DockStyle.Fill;
            grid.ColumnCount = columns;
            grid.AutoScroll = true;
            if (columns == 2)
            {
                grid.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, 180f));
                grid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100f));
            }
            else
            {
                grid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100f));
            }
            return grid;
        }

        static Panel Card()
        {
            Panel card = new Panel();
            card.Dock = DockStyle.Fill;
            card.BackColor = Surface;
            card.Margin = new Padding(0, 0, 0, 10);
            return card;
        }

        static FlowLayoutPanel Flow()
        {
            FlowLayoutPanel flow = new FlowLayoutPanel();
            flow.AutoSize = true;
            flow.Dock = DockStyle.Fill;
            flow.Margin = new Padding(0, 0, 0, 4);
            return flow;
        }

        static Label MutedLabel(Point at)
        {
            Label label = new Label();
            label.AutoSize = true;
            label.ForeColor = Muted;
            label.Location = at;
            return label;
        }

        static Button PrimaryButton(string text)
        {
            Button button = PlainButton(text);
            button.BackColor = Brand;
            button.ForeColor = Color.White;
            button.FlatAppearance.BorderColor = Brand;
            return button;
        }

        static Button PlainButton(string text)
        {
            Button button = new Button();
            button.Text = text;
            button.FlatStyle = FlatStyle.Flat;
            button.FlatAppearance.BorderColor = Color.FromArgb(207, 214, 225);
            button.BackColor = Color.White;
            button.ForeColor = Ink;
            button.AutoSize = true;
            button.MinimumSize = new Size(96, 34);
            button.Padding = new Padding(8, 0, 8, 0);
            button.Margin = new Padding(0, 0, 8, 6);
            button.Cursor = Cursors.Hand;
            return button;
        }

        static TextBox Field(TableLayoutPanel grid, string label, string hint)
        {
            Label caption = new Label();
            caption.Text = label;
            caption.AutoSize = true;
            caption.Anchor = AnchorStyles.Left;
            caption.Margin = new Padding(2, 9, 8, 6);
            TextBox box = new TextBox();
            box.Dock = DockStyle.Fill;
            box.Margin = new Padding(0, 4, 0, 6);
            SetCue(box, hint);
            grid.Controls.Add(caption);
            grid.Controls.Add(box);
            return box;
        }

        static CheckBox Check(TableLayoutPanel grid, string text)
        {
            CheckBox box = new CheckBox();
            box.Text = text;
            box.AutoSize = true;
            box.Margin = new Padding(2, 6, 0, 6);
            grid.Controls.Add(box);
            grid.SetColumnSpan(box, 2);
            return box;
        }

        // A docked table hands all spare height to its last row; give it an empty one
        // so the real last field keeps its label beside it.
        static void Filler(TableLayoutPanel grid)
        {
            Panel filler = new Panel();
            filler.Height = 1;
            filler.Margin = Padding.Empty;
            grid.Controls.Add(filler);
            grid.SetColumnSpan(filler, 2);
        }

        static void Section(TableLayoutPanel grid, string text)
        {
            Label label = new Label();
            label.Text = text;
            label.AutoSize = true;
            label.Font = new Font("Segoe UI Semibold", 10f);
            label.Margin = new Padding(2, 16, 0, 4);
            grid.Controls.Add(label);
            grid.SetColumnSpan(label, 2);
        }

        [System.Runtime.InteropServices.DllImport("user32.dll", CharSet = System.Runtime.InteropServices.CharSet.Unicode)]
        static extern IntPtr SendMessage(IntPtr hWnd, int msg, IntPtr wParam, string lParam);

        static void SetCue(TextBox box, string hint)
        {
            if (string.IsNullOrEmpty(hint)) return;
            box.HandleCreated += delegate { SendMessage(box.Handle, 0x1501, (IntPtr)1, hint); };   // EM_SETCUEBANNER
        }

        // ------------------------------------------------------------ status

        void RefreshStatus()
        {
            if (Interlocked.Exchange(ref refreshing, 1) == 1) return;
            ThreadPool.QueueUserWorkItem(delegate
            {
                Snapshot snap = Snapshot.Take(root);
                try { BeginInvoke((MethodInvoker)delegate { ShowStatus(snap); }); }
                catch (InvalidOperationException) { }   // the window closed meanwhile
                finally { Interlocked.Exchange(ref refreshing, 0); }
            });
        }

        void ShowStatus(Snapshot s)
        {
            if (!s.Installed && s.SupervisorUp)
            {
                Status(Warn, "Running (older install)", "Started by the older scheduled task, not a Windows service. Reinstall to switch to services.msc.");
            }
            else if (!s.Installed)
            {
                Status(Muted, "Not installed", "Animesha runs only when started by hand. Install the service to start it with Windows.");
            }
            else if (s.State == ServiceControllerStatus.Running)
            {
                Status(Ok, "Running", "Windows service \"" + ServiceDisplay + "\" - " + s.StartMode + ", Local System");
            }
            else if (s.State == ServiceControllerStatus.Stopped)
            {
                Status(Bad, "Stopped", "Windows service \"" + ServiceDisplay + "\" - " + s.StartMode + ". Cameras that were running come back on Start.");
            }
            else
            {
                Status(Warn, s.State.ToString(), "Windows service \"" + ServiceDisplay + "\" is changing state...");
            }
            consoleLine.Text = s.ConsoleUp ? "Console: answering at " + ConsoleUrl : "Console: not answering";
            consoleLine.ForeColor = s.ConsoleUp ? Ok : Muted;
            runLine.Text = s.RunInfo ?? "";
            installBtn.Text = s.Installed || s.SupervisorUp ? "Reinstall / update" : "Install service";
            bool idle = !busy;
            installBtn.Enabled = idle;
            uninstallBtn.Enabled = idle && s.Installed;
            startBtn.Enabled = idle && s.Installed && s.State == ServiceControllerStatus.Stopped;
            stopBtn.Enabled = idle && s.Installed && s.State == ServiceControllerStatus.Running;
            restartBtn.Enabled = idle && s.Installed && s.State == ServiceControllerStatus.Running;
            relayLine.Text = s.Relay ?? "";
        }

        void Status(Color color, string title, string detail)
        {
            statusDot.BackColor = color;
            statusTitle.ForeColor = color;
            statusTitle.Text = title;
            statusDetail.Text = detail;
        }

        class Snapshot
        {
            public bool Installed;
            public ServiceControllerStatus State;
            public string StartMode = "";
            public bool ConsoleUp;
            public bool SupervisorUp;
            public string RunInfo;
            public string Relay;

            public static Snapshot Take(string root)
            {
                Snapshot s = new Snapshot();
                try
                {
                    using (ServiceController sc = new ServiceController(ServiceName))
                    {
                        s.State = sc.Status;
                        s.Installed = true;
                    }
                }
                catch (InvalidOperationException) { s.Installed = false; }
                if (s.Installed) s.StartMode = StartModeOf();
                string auth = Get(ConsoleUrl + "api/auth/state");
                s.ConsoleUp = auth != null;
                s.SupervisorUp = LockHeld();
                s.RunInfo = RunInfoOf(root);
                s.Relay = RelayOf(s.ConsoleUp);
                return s;
            }

            static string StartModeOf()
            {
                using (RegistryKey key = Registry.LocalMachine.OpenSubKey(@"SYSTEM\CurrentControlSet\Services\" + ServiceName))
                {
                    if (key == null) return "";
                    int start = Convert.ToInt32(key.GetValue("Start", 3));
                    int delayed = Convert.ToInt32(key.GetValue("DelayedAutostart", 0));
                    if (start == 2) return delayed == 1 ? "Automatic (delayed)" : "Automatic";
                    if (start == 3) return "Manual";
                    if (start == 4) return "Disabled";
                    return "Start " + start;
                }
            }

            static string RunInfoOf(string root)
            {
                try
                {
                    string path = Path.Combine(root, "data", "service.json");
                    if (!File.Exists(path)) return null;
                    Dictionary<string, object> status = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(File.ReadAllText(path));
                    object started, restarts, reason, pid;
                    status.TryGetValue("started", out started);
                    status.TryGetValue("restarts", out restarts);
                    status.TryGetValue("last_reason", out reason);
                    status.TryGetValue("pid", out pid);
                    if (pid == null || started == null) return null;
                    string text = "Up since " + DateTime.Parse(started.ToString()).ToString("d MMM, HH:mm")
                        + "  -  " + (restarts ?? 0) + " automatic restart" + (Convert.ToInt32(restarts ?? 0) == 1 ? "" : "s");
                    if (reason != null) text += " (last: " + reason + ")";
                    return text;
                }
                catch (Exception) { return null; }
            }

            static string RelayOf(bool consoleUp)
            {
                if (!consoleUp) return "The console is not running, so there is no connection to report.";
                int code;
                string body = Get(ConsoleUrl + "api/relay/status", out code);
                if (code == 401) return "Protected by the console password -- see Settings > Remote access in the console.";
                if (code == 404) return "The running console is older than remote access. Restart the service (or Reinstall / update) to load it.";
                if (body == null) return "No answer from the console.";
                try
                {
                    Dictionary<string, object> r = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(body);
                    object message, served;
                    r.TryGetValue("message", out message);
                    r.TryGetValue("served", out served);
                    return (message ?? "") + "   Requests answered: " + (served ?? 0);
                }
                catch (Exception) { return null; }
            }

            public static string Get(string url)
            {
                int code;
                return Get(url, out code);
            }

            public static string Get(string url, out int code)
            {
                code = 0;
                try
                {
                    HttpWebRequest request = (HttpWebRequest)WebRequest.Create(url.Replace("localhost", "127.0.0.1"));
                    request.Timeout = 2000;
                    request.Proxy = null;
                    using (HttpWebResponse response = (HttpWebResponse)request.GetResponse())
                    using (StreamReader reader = new StreamReader(response.GetResponseStream(), Encoding.UTF8))
                    {
                        code = (int)response.StatusCode;
                        return reader.ReadToEnd();
                    }
                }
                catch (WebException error)
                {
                    HttpWebResponse response = error.Response as HttpWebResponse;
                    if (response != null) code = (int)response.StatusCode;
                    return null;
                }
                catch (Exception) { return null; }
            }

            // The supervisor (src.service) holds this loopback port while it runs,
            // whoever started it -- the service, the older task, or a person.
            static bool LockHeld()
            {
                System.Net.Sockets.TcpListener probe = new System.Net.Sockets.TcpListener(IPAddress.Loopback, 8798);
                try { probe.Start(); probe.Stop(); return false; }
                catch (System.Net.Sockets.SocketException) { return true; }
            }
        }

        // ------------------------------------------------------------ service actions

        static bool IsAdmin()
        {
            return new WindowsPrincipal(WindowsIdentity.GetCurrent()).IsInRole(WindowsBuiltInRole.Administrator);
        }

        void Elevated(string action)
        {
            if (action == "uninstall" && MessageBox.Show(this,
                    "Uninstall the Animesha service?\n\nCameras, sync and remote access stop, and Animesha no longer starts with Windows. "
                    + "Settings and data are kept.", "Animesha Manager", MessageBoxButtons.OKCancel, MessageBoxIcon.Warning) != DialogResult.OK)
                return;
            if (action == "stop" && MessageBox.Show(this,
                    "Stop Animesha?\n\nCameras, Stock2Track sync and remote access stop until the service is started again. "
                    + "The cameras that were running come back on Start.", "Animesha Manager", MessageBoxButtons.OKCancel, MessageBoxIcon.Question) != DialogResult.OK)
                return;
            if (IsAdmin())
            {
                Run(action);
                return;
            }
            try
            {
                ProcessStartInfo info = new ProcessStartInfo(Application.ExecutablePath, "--action " + action);
                info.Verb = "runas";
                info.UseShellExecute = true;
                Process.Start(info);
                Close();   // the Administrator window takes over
            }
            catch (Win32Exception error)
            {
                // 1223: the person answered No. Anything else: Windows would not
                // even ask (policy, or a parent process that cannot elevate).
                if (error.NativeErrorCode == 1223)
                    Log("Administrator permission was not given, so nothing was changed.");
                else
                    NoElevation(error.Message);
            }
            catch (Exception error)
            {
                NoElevation(error.Message);
            }
        }

        void NoElevation(string why)
        {
            Log("Windows did not open the Administrator prompt: " + why);
            Log("Close this window and open Animesha Manager from the Start menu or desktop, then try again.");
            Log("Or, in PowerShell as Administrator:  cd \"" + root + "\"; .\\start.cmd install-service");
        }

        public void Run(string action)
        {
            tabs.SelectedIndex = 0;
            busy = true;
            RefreshStatus();
            ThreadPool.QueueUserWorkItem(delegate
            {
                try
                {
                    if (action == "install") Script("install-service");
                    else if (action == "uninstall") Script("uninstall-service");
                    else ControlService(action);
                }
                catch (Exception error)
                {
                    Log("Failed: " + error.Message);
                }
                finally
                {
                    busy = false;
                    try { BeginInvoke((MethodInvoker)delegate { RefreshStatus(); }); } catch (InvalidOperationException) { }
                }
            });
        }

        void Script(string mode)
        {
            Log("> start.ps1 " + mode);
            ProcessStartInfo info = new ProcessStartInfo("powershell.exe",
                "-NoProfile -ExecutionPolicy Bypass -File \"" + Path.Combine(root, "start.ps1") + "\" " + mode);
            info.WorkingDirectory = root;
            info.UseShellExecute = false;
            info.CreateNoWindow = true;
            info.RedirectStandardOutput = true;
            info.RedirectStandardError = true;
            using (Process process = new Process())
            {
                process.StartInfo = info;
                process.OutputDataReceived += delegate(object s, DataReceivedEventArgs e) { if (e.Data != null) Log(e.Data); };
                process.ErrorDataReceived += delegate(object s, DataReceivedEventArgs e) { if (e.Data != null) Log(e.Data); };
                process.Start();
                process.BeginOutputReadLine();
                process.BeginErrorReadLine();
                process.WaitForExit();
                Log(process.ExitCode == 0 ? "Done." : "Finished with errors (exit code " + process.ExitCode + ").");
            }
        }

        void ControlService(string action)
        {
            using (ServiceController sc = new ServiceController(ServiceName))
            {
                TimeSpan wait = TimeSpan.FromSeconds(120);
                if (action == "stop" || action == "restart")
                {
                    Log("Stopping " + ServiceDisplay + " (cameras, sync and remote access)...");
                    if (sc.Status != ServiceControllerStatus.Stopped) sc.Stop();
                    sc.WaitForStatus(ServiceControllerStatus.Stopped, wait);
                    Log("Stopped.");
                }
                if (action == "start" || action == "restart")
                {
                    Log("Starting " + ServiceDisplay + "...");
                    sc.Start();
                    sc.WaitForStatus(ServiceControllerStatus.Running, wait);
                    for (int i = 0; i < 30 && Snapshot.Get(ConsoleUrl + "api/auth/state") == null; i++) Thread.Sleep(2000);
                    Log(Snapshot.Get(ConsoleUrl + "api/auth/state") != null
                        ? "Running. The console answers at " + ConsoleUrl
                        : "Running, but the console has not answered yet -- see Show service log.");
                }
            }
        }

        void ShowLog()
        {
            string path = Path.Combine(root, "data", "logs", "service.log");
            if (!File.Exists(path)) { Log("No service log yet (" + path + ")."); return; }
            string[] lines;
            using (FileStream stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
            using (StreamReader reader = new StreamReader(stream, Encoding.UTF8))
            {
                lines = reader.ReadToEnd().Split('\n');
            }
            int from = Math.Max(0, lines.Length - 60);
            Log("--- last lines of " + path);
            for (int i = from; i < lines.Length; i++) if (lines[i].Trim().Length > 0) Log(lines[i].TrimEnd('\r'));
        }

        void Log(string line)
        {
            MethodInvoker append = delegate
            {
                output.AppendText(line + Environment.NewLine);
            };
            try
            {
                if (InvokeRequired) BeginInvoke(append); else append();
            }
            catch (InvalidOperationException) { }
        }

        static void Shell(string target)
        {
            try { Process.Start(new ProcessStartInfo(target) { UseShellExecute = true }); }
            catch (Exception error) { MessageBox.Show(error.Message, "Animesha Manager"); }
        }

        // ------------------------------------------------------------ settings

        string Python(string args, byte[] input)
        {
            if (!File.Exists(python)) return null;
            ProcessStartInfo info = new ProcessStartInfo(python, "-m src.edge_settings " + args);
            info.WorkingDirectory = root;
            info.UseShellExecute = false;
            info.CreateNoWindow = true;
            info.RedirectStandardOutput = true;
            info.RedirectStandardError = true;
            info.RedirectStandardInput = true;
            info.EnvironmentVariables["PYTHONUTF8"] = "1";
            using (Process process = Process.Start(info))
            {
                if (input != null) process.StandardInput.BaseStream.Write(input, 0, input.Length);
                process.StandardInput.Close();
                string text = process.StandardOutput.ReadToEnd();
                string errors = process.StandardError.ReadToEnd();
                process.WaitForExit(60000);
                if (text.Trim().Length == 0 && errors.Trim().Length > 0) throw new Exception(errors.Trim());
                return text;
            }
        }

        void LoadSettings()
        {
            string text;
            try { text = Python("get", null); }
            catch (Exception error) { settingsNote.Text = "Could not read the settings: " + error.Message; return; }
            if (text == null)
            {
                settingsNote.Text = "Animesha is not set up on this PC yet -- Install the service first.";
                saveBtn.Enabled = false;
                return;
            }
            Dictionary<string, object> data = json.Deserialize<Dictionary<string, object>>(text);
            Dictionary<string, object> s = (Dictionary<string, object>)data["settings"];
            original.Clear();
            foreach (KeyValuePair<string, object> pair in s) original[pair.Key] = Convert.ToString(pair.Value);
            siteName.Text = original["site.name"];
            openTime.Text = original["site.open_time"];
            closeTime.Text = original["site.close_time"];
            s2tOn.Checked = original["s2t.enabled"] == "1";
            s2tUrl.Text = original["s2t.url"];
            s2tDevice.Text = original["s2t.device_id"];
            s2tKey.Text = original["s2t.api_key"];
            goods.Checked = original["s2t.sync_goods"] != "0";
            visitors.Checked = original["s2t.sync_visitors"] != "0";
            attendance.Checked = original["s2t.sync_attendance"] == "1";
            relayOn.Checked = original["relay.enabled"] == "1";
            relayUrl.Text = original["relay.url"];
            relaySite.Text = original["relay.site"];
            relayKey.Text = original["relay.key"];
            pwd.Text = pwd2.Text = "";
            bool protectedConsole = Convert.ToBoolean(data["console_password_set"]);
            pwdState.Text = protectedConsole
                ? "The console is protected: anyone opening it must sign in. Type a new password to change it."
                : "The console has no password: anyone on this PC can see faces and change settings.";
            pwdState.ForeColor = protectedConsole ? Ok : Warn;
            settingsNote.Text = "Cameras on this PC: " + data["cameras"] + ".  Saved settings reach a running service by themselves.";
        }

        void SaveSettings()
        {
            Dictionary<string, string> now = new Dictionary<string, string>();
            now["site.name"] = siteName.Text.Trim();
            now["site.open_time"] = openTime.Text.Trim();
            now["site.close_time"] = closeTime.Text.Trim();
            now["s2t.enabled"] = s2tOn.Checked ? "1" : "0";
            now["s2t.url"] = s2tUrl.Text.Trim();
            now["s2t.device_id"] = s2tDevice.Text.Trim();
            now["s2t.api_key"] = s2tKey.Text.Trim();
            now["s2t.sync_goods"] = goods.Checked ? "1" : "0";
            now["s2t.sync_visitors"] = visitors.Checked ? "1" : "0";
            now["s2t.sync_attendance"] = attendance.Checked ? "1" : "0";
            now["relay.enabled"] = relayOn.Checked ? "1" : "0";
            now["relay.url"] = relayUrl.Text.Trim();
            now["relay.site"] = relaySite.Text.Trim().ToLowerInvariant();
            now["relay.key"] = relayKey.Text.Trim();

            foreach (string time in new string[] { now["site.open_time"], now["site.close_time"] })
            {
                TimeSpan parsed;
                if (!TimeSpan.TryParse(time, out parsed) || parsed.TotalHours >= 24)
                {
                    MessageBox.Show(this, "Opening hours are times like 09:00 or 21:30.", "Animesha Manager");
                    return;
                }
            }
            if (pwd.Text != pwd2.Text)
            {
                MessageBox.Show(this, "The two console passwords differ.", "Animesha Manager");
                return;
            }
            if (pwd.Text.Length > 0 && pwd.Text.Length < 6)
            {
                MessageBox.Show(this, "Use at least 6 characters for the console password.", "Animesha Manager");
                return;
            }

            // Only what changed -- and a secret only when a new one was typed,
            // never the mask it was shown as.
            Dictionary<string, string> changed = new Dictionary<string, string>();
            foreach (KeyValuePair<string, string> pair in now)
            {
                string before;
                original.TryGetValue(pair.Key, out before);
                if (pair.Value == (before ?? "")) continue;
                if (pair.Value == Mask) continue;
                changed[pair.Key] = pair.Value;
            }
            Dictionary<string, object> payload = new Dictionary<string, object>();
            payload["settings"] = changed;
            if (pwd.Text.Length > 0) payload["console_password"] = pwd.Text;
            if (changed.Count == 0 && pwd.Text.Length == 0)
            {
                settingsNote.Text = "Nothing changed.";
                return;
            }
            try
            {
                string reply = Python("set", new UTF8Encoding(false).GetBytes(json.Serialize(payload)));
                Dictionary<string, object> result = json.Deserialize<Dictionary<string, object>>(reply);
                if (!Convert.ToBoolean(result["ok"]))
                {
                    MessageBox.Show(this, Convert.ToString(result["error"]), "Animesha Manager");
                    return;
                }
                LoadSettings();
                settingsNote.Text = "Saved. A running service picks this up by itself (Stock2Track on/off within 30 seconds).";
                settingsNote.ForeColor = Ok;
            }
            catch (Exception error)
            {
                MessageBox.Show(this, "Could not save: " + error.Message, "Animesha Manager");
            }
        }

        // ------------------------------------------------------------ entry

        // Renders every tab to PNG files without showing anything: how the
        // window was checked while it was being built.
        void Screenshots(string folder)
        {
            ShowInTaskbar = false;
            StartPosition = FormStartPosition.Manual;
            Location = new Point(-4000, -4000);
            Show();
            LoadSettings();
            ShowStatus(Snapshot.Take(root));
            ShowLog();
            Directory.CreateDirectory(folder);
            for (int i = 0; i < tabs.TabCount; i++)
            {
                tabs.SelectedIndex = i;
                Application.DoEvents();
                using (Bitmap bitmap = new Bitmap(Width, Height))
                {
                    DrawToBitmap(bitmap, new Rectangle(0, 0, Width, Height));
                    bitmap.Save(Path.Combine(folder, "manager-" + i + ".png"), System.Drawing.Imaging.ImageFormat.Png);
                }
            }
            Close();
        }

        [STAThread]
        public static void Main(string[] args)
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            ManagerForm form = new ManagerForm();
            if (args.Length == 2 && args[0] == "--screenshot")
            {
                form.Screenshots(args[1]);
                return;
            }
            if (args.Length == 2 && args[0] == "--action")
            {
                string action = args[1];
                form.Shown += delegate { form.Run(action); };
            }
            Application.Run(form);
        }
    }
}
