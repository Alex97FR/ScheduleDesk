using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Reflection;
using System.Threading;
using System.Windows.Forms;

[assembly: AssemblyTitle("日程台")]
[assembly: AssemblyProduct("日程台")]
[assembly: AssemblyVersion("1.0.2.0")]
[assembly: AssemblyFileVersion("1.0.2.0")]

namespace ScheduleDesk.Packager
{
    /// <summary>
    /// Single-file Windows entry stub that verifies, caches, and launches the bundled desktop app.
    /// </summary>
    internal static class SingleFileEntry
    {
        [STAThread]
        private static int Main(string[] launchArgs)
        {
            bool verifyOnly = HasVerifyFlag(launchArgs);
            try
            {
                string selfExecutablePath = typeof(SingleFileEntry).Assembly.Location;
                using (FileStream executableStream = new FileStream(selfExecutablePath, FileMode.Open, FileAccess.Read, FileShare.Read))
                {
                    BundleDescriptor bundleInfo = BundleHeader.ReadTrailer(executableStream);
                    string targetDirectory = BundleExtractor.GetTargetBundleDirectory(bundleInfo);

                    if (verifyOnly)
                    {
                        BundleExtractor.EnsureBundleExtracted(executableStream, bundleInfo, null);
                        Console.WriteLine("BUNDLE_VERIFY_OK:" + targetDirectory);
                        return 0;
                    }

                    if (!BundleExtractor.IsBundleReady(targetDirectory, bundleInfo.Sha256Hex))
                    {
                        ExtractWithProgressDialog(executableStream, bundleInfo);
                    }

                    LaunchBundledDesktop(targetDirectory);
                    return 0;
                }
            }
            catch (Exception error)
            {
                if (verifyOnly)
                {
                    Console.Error.WriteLine("BUNDLE_VERIFY_FAILED: " + error.Message);
                    return 1;
                }

                MessageBox.Show(
                    "启动日程台失败：\n\n" + error.Message,
                    "日程台",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error);
                return 1;
            }
        }

        private static bool HasVerifyFlag(string[] launchArgs)
        {
            if (launchArgs == null)
            {
                return false;
            }

            for (int index = 0; index < launchArgs.Length; index++)
            {
                if (string.Equals(launchArgs[index], "--verify-bundle", StringComparison.OrdinalIgnoreCase))
                {
                    return true;
                }
            }
            return false;
        }

        private static void ExtractWithProgressDialog(FileStream executableStream, BundleDescriptor bundleInfo)
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);

            using (PreparationProgressForm progressForm = new PreparationProgressForm())
            {
                Exception workerException = null;
                progressForm.Shown += delegate
                {
                    Thread workerThread = new Thread(delegate()
                    {
                        try
                        {
                            BundleExtractor.EnsureBundleExtracted(
                                executableStream,
                                bundleInfo,
                                delegate(int completedCount, int totalCount)
                                {
                                    progressForm.UpdateExtractionProgress(completedCount, totalCount);
                                });
                        }
                        catch (Exception ex)
                        {
                            workerException = ex;
                        }
                        finally
                        {
                            progressForm.CompleteAndClose();
                        }
                    });
                    workerThread.IsBackground = true;
                    workerThread.Start();
                };

                Application.Run(progressForm);
                if (workerException != null)
                {
                    throw workerException;
                }
            }
        }

        private static void LaunchBundledDesktop(string targetDirectory)
        {
            string launcherExePath = Path.Combine(targetDirectory, "ScheduleDesk.exe");
            if (!File.Exists(launcherExePath))
            {
                throw new FileNotFoundException("缓存目录缺少 ScheduleDesk.exe。", launcherExePath);
            }

            ProcessStartInfo startInfo = new ProcessStartInfo(launcherExePath)
            {
                UseShellExecute = false,
                WorkingDirectory = targetDirectory
            };
            Process.Start(startInfo);
        }
    }

    /// <summary>
    /// Minimal progress window shown only on initial cold extraction or upgrade.
    /// </summary>
    internal sealed class PreparationProgressForm : Form
    {
        private readonly ProgressBar _progressBar;
        private readonly Label _statusLabel;

        public PreparationProgressForm()
        {
            Text = "日程台";
            FormBorderStyle = FormBorderStyle.FixedDialog;
            StartPosition = FormStartPosition.CenterScreen;
            MaximizeBox = false;
            MinimizeBox = false;
            ControlBox = false;
            ClientSize = new Size(380, 110);
            Font = new Font("Microsoft YaHei UI", 9.5F, FontStyle.Regular);

            _statusLabel = new Label
            {
                Text = "首次运行正在校验并准备本地环境，请稍候...",
                Location = new Point(20, 20),
                Size = new Size(340, 24)
            };

            _progressBar = new ProgressBar
            {
                Location = new Point(20, 56),
                Size = new Size(340, 22),
                Minimum = 0,
                Maximum = 100,
                Style = ProgressBarStyle.Continuous
            };

            Controls.Add(_statusLabel);
            Controls.Add(_progressBar);
        }

        public void UpdateExtractionProgress(int completedCount, int totalCount)
        {
            if (IsDisposed || !IsHandleCreated || totalCount <= 0)
            {
                return;
            }

            int percent = (completedCount * 100) / totalCount;
            if (percent < 0) percent = 0;
            if (percent > 100) percent = 100;

            try
            {
                BeginInvoke((MethodInvoker)delegate
                {
                    if (!IsDisposed)
                    {
                        _progressBar.Value = percent;
                    }
                });
            }
            catch
            {
                // Ignore progress dispatch race when form is closing.
            }
        }

        public void CompleteAndClose()
        {
            if (IsDisposed || !IsHandleCreated)
            {
                return;
            }

            try
            {
                BeginInvoke((MethodInvoker)delegate
                {
                    if (!IsDisposed)
                    {
                        _progressBar.Value = 100;
                        Close();
                    }
                });
            }
            catch
            {
                // Ignore close dispatch race if window handle was already torn down.
            }
        }
    }
}
