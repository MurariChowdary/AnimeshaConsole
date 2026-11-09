using System;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

public class Runner {
    [STAThread]
    public static void Main() {
        AppDomain.CurrentDomain.UnhandledException += (s, e) => {
            File.AppendAllText("runner_log.txt", "Unhandled: " + e.ExceptionObject.ToString() + "\n");
        };
        Application.ThreadException += (s, e) => {
            File.AppendAllText("runner_log.txt", "ThreadEx: " + e.Exception.ToString() + "\n");
        };
        try {
            File.AppendAllText("runner_log.txt", "Starting Stock2Track...\n");
            var asm = Assembly.LoadFrom("Stock2Track.exe");
            var entry = asm.EntryPoint;
            var pars = entry.GetParameters().Length == 0 ? null : new object[] { new string[0] };
            entry.Invoke(null, pars);
            File.AppendAllText("runner_log.txt", "Finished cleanly.\n");
        } catch (Exception ex) {
            File.AppendAllText("runner_log.txt", "Catch: " + ex.ToString() + "\n");
            if (ex.InnerException != null) {
                File.AppendAllText("runner_log.txt", "Inner: " + ex.InnerException.ToString() + "\n");
            }
        }
    }
}
