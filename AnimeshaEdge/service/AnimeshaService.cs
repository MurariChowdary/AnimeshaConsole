// Animesha Edge Server -- the Windows service (services.msc) that keeps Animesha running.
//
// What it does: starts `python -m src.service` (the supervisor, which keeps the
// console up, and the console keeps cameras, schedules, sync and remote access
// up), restarts it if it ever exits, and on Stop / Restart / shutdown halts the
// whole tree -- cameras included -- in a way that remembers which cameras were
// running, so they come straight back on the next start.
//
// Why a few lines of C# and not a Python service: Windows only talks to a
// service through the Service Control Manager protocol, which Python can speak
// only through pywin32 -- awkward inside a virtualenv and as SYSTEM. This is
// compiled at install time by the C# compiler every Windows 10/11 already has
// (.NET Framework 4, csc.exe): nothing to download, nothing third-party, and the
// source is right here to read. start.ps1 install-service builds and registers it.
//
// Layout it expects: this exe in <repo>\service\, the venv in <repo>\.venv\.
// Its own log: <repo>\data\logs\service.log (the console's is console.log).
//
// Arguments (from the service's command line, or after --run) pass straight to
// src.service, e.g. --port. `--run` runs it in a console window instead of as a
// service, for checking it by hand: type anything (or close input) to stop.
//
// Written for C# 5, the version that compiler speaks.

using System;
using System.Diagnostics;
using System.IO;
using System.ServiceProcess;
using System.Threading;

[assembly: System.Reflection.AssemblyTitle("Animesha Edge Server")]
[assembly: System.Reflection.AssemblyProduct("Animesha")]

namespace Animesha
{
    public class EdgeService : ServiceBase
    {
        public const string Name = "AnimeshaEdge";
        const long LogLimit = 5 * 1024 * 1024;
        static readonly int[] Backoff = { 5, 10, 30, 60 };   // seconds, after quick repeated exits

        readonly string root;
        readonly string python;
        readonly string logPath;
        readonly string extraArgs;
        readonly object logLock = new object();
        volatile bool stopping;
        Process supervisor;
        Thread watcher;

        public EdgeService(string[] args)
        {
            ServiceName = Name;
            CanStop = true;
            CanShutdown = true;
            AutoLog = true;   // start/stop also land in the Windows Application event log
            string exeDir = AppDomain.CurrentDomain.BaseDirectory;
            root = Path.GetFullPath(Path.Combine(exeDir, ".."));
            python = Path.Combine(root, ".venv", "Scripts", "python.exe");
            logPath = Path.Combine(root, "data", "logs", "service.log");
            extraArgs = Quote(args);
        }

        static string Quote(string[] args)
        {
            string joined = "";
            foreach (string arg in args)
            {
                joined += " " + (arg.IndexOf(' ') >= 0 ? "\"" + arg + "\"" : arg);
            }
            return joined;
        }

        protected override void OnStart(string[] args)
        {
            Directory.CreateDirectory(Path.GetDirectoryName(logPath));
            if (!File.Exists(python))
            {
                Log("No Python virtualenv at " + python + " -- run start.cmd once to set it up.");
                throw new InvalidOperationException("Animesha's Python environment is missing: " + python);
            }
            Log("=== service starting (" + root + ")");
            stopping = false;
            watcher = new Thread(Watch);
            watcher.IsBackground = true;
            watcher.Start();
        }

        // Keep the supervisor running. It already restarts the console; this
        // restarts *it*, should it ever exit (crash, killed by hand).
        void Watch()
        {
            int quickFailures = 0;
            while (!stopping)
            {
                DateTime started = DateTime.Now;
                try
                {
                    supervisor = Launch("-u -m src.service" + extraArgs);
                    supervisor.WaitForExit();
                    if (stopping) break;
                    Log("supervisor exited with code " + supervisor.ExitCode);
                }
                catch (Exception error)
                {
                    Log("could not start the supervisor: " + error.Message);
                }
                quickFailures = (DateTime.Now - started).TotalSeconds < 60 ? quickFailures + 1 : 0;
                int pause = Backoff[Math.Min(Math.Max(quickFailures - 1, 0), Backoff.Length - 1)];
                Log("starting it again in " + pause + " s");
                for (int i = 0; i < pause * 10 && !stopping; i++) Thread.Sleep(100);
            }
        }

        Process Launch(string arguments)
        {
            ProcessStartInfo info = new ProcessStartInfo(python, arguments);
            info.WorkingDirectory = root;
            info.UseShellExecute = false;
            info.CreateNoWindow = true;
            info.RedirectStandardOutput = true;
            info.RedirectStandardError = true;
            // Its own (closed) input, never ours: in --run mode we hold a read
            // open on ours, and Windows makes anything sharing that pipe wait.
            info.RedirectStandardInput = true;
            info.EnvironmentVariables["PYTHONUTF8"] = "1";
            info.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
            Process process = new Process();
            process.StartInfo = info;
            process.OutputDataReceived += delegate(object s, DataReceivedEventArgs e) { if (e.Data != null) Log(e.Data); };
            process.ErrorDataReceived += delegate(object s, DataReceivedEventArgs e) { if (e.Data != null) Log(e.Data); };
            process.Start();
            process.StandardInput.Close();
            process.BeginOutputReadLine();
            process.BeginErrorReadLine();
            return process;
        }

        protected override void OnStop() { Halt("stop requested"); }

        protected override void OnShutdown() { Halt("Windows is shutting down"); }

        // Stop everything Animesha runs, remembering which cameras were on
        // (src.service --stop halts them; the console resumes them next start).
        void Halt(string why)
        {
            stopping = true;
            Log("=== service stopping: " + why);
            try { RequestAdditionalTime(60000); } catch (InvalidOperationException) { /* --run mode */ }
            try
            {
                using (Process stop = Launch("-u -m src.service --stop" + extraArgs))
                {
                    if (!stop.WaitForExit(45000)) Log("stop did not finish in 45 s; ending what is left");
                }
            }
            catch (Exception error)
            {
                Log("stop failed: " + error.Message);
            }
            Process current = supervisor;
            if (current != null && !current.HasExited) KillTree(current.Id);
            Log("=== service stopped");
        }

        static void KillTree(int pid)
        {
            ProcessStartInfo info = new ProcessStartInfo("taskkill", "/T /F /PID " + pid);
            info.UseShellExecute = false;
            info.CreateNoWindow = true;
            using (Process kill = Process.Start(info)) { kill.WaitForExit(15000); }
        }

        void Log(string line)
        {
            lock (logLock)
            {
                try
                {
                    FileInfo file = new FileInfo(logPath);
                    if (file.Exists && file.Length > LogLimit)
                    {
                        string old = logPath + ".1";
                        if (File.Exists(old)) File.Delete(old);
                        File.Move(logPath, old);
                    }
                    File.AppendAllText(logPath, DateTime.Now.ToString("yyyy-MM-ddTHH:mm:ss") + " " + line + Environment.NewLine);
                }
                catch (IOException) { /* a log line is never worth stopping the service for */ }
                catch (UnauthorizedAccessException) { }
            }
        }

        public static int Main(string[] args)
        {
            if (args.Length > 0 && args[0] == "--run")
            {
                string[] rest = new string[args.Length - 1];
                Array.Copy(args, 1, rest, 0, rest.Length);
                EdgeService service = new EdgeService(rest);
                service.OnStart(rest);
                Console.WriteLine("Animesha service host running in this window. Press Enter to stop.");
                Console.ReadLine();
                service.Halt("stopped from the console window");
                return 0;
            }
            if (Environment.UserInteractive)
            {
                Console.WriteLine("This is the Animesha Edge Server Windows service.");
                Console.WriteLine("Install it with:  .\\start.cmd install-service   (as Administrator)");
                Console.WriteLine("Then manage it in services.msc, or: .\\start.cmd service-status");
                return 1;
            }
            ServiceBase.Run(new EdgeService(args));
            return 0;
        }
    }
}
