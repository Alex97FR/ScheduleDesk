using System;
using System.IO;
using System.Threading;
using Microsoft.Win32;

namespace ScheduleDesk.Packager
{
    /// <summary>
    /// Handles auto-startup path migration and best-effort cleanup of stale extracted bundles.
    /// </summary>
    internal static class BundleMaintenance
    {
        private const string StartupRunKeyPath = @"Software\Microsoft\Windows\CurrentVersion\Run";
        private const string StartupValueName = "ScheduleDesk";

        public static void SyncStartupAndPruneOldBundles(string bundleRoot, string activeTargetDirectory)
        {
            string bundleRootWithSep = Path.GetFullPath(bundleRoot)
                .TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar)
                + Path.DirectorySeparatorChar;
            string activeExePath = Path.Combine(activeTargetDirectory, "ScheduleDesk.exe");

            MigrateStartupRegistryIfInsideBundle(bundleRootWithSep, activeExePath);
            PruneUnusedDirectories(bundleRoot, activeTargetDirectory);
        }

        public static void MoveDirectoryWithRetry(string sourceDirectory, string destinationDirectory)
        {
            for (int attempt = 0; attempt < 10; attempt++)
            {
                try
                {
                    Directory.Move(sourceDirectory, destinationDirectory);
                    return;
                }
                catch (Exception error)
                {
                    bool isTransient = (error is IOException) || (error is UnauthorizedAccessException);
                    if (!isTransient || attempt == 9)
                    {
                        throw;
                    }
                    // Brief pause allows antivirus real-time scans on newly written files to finish.
                    Thread.Sleep(250);
                }
            }
        }

        public static void DeleteDirectoryQuietly(string directoryPath)
        {
            try
            {
                if (Directory.Exists(directoryPath))
                {
                    Directory.Delete(directoryPath, true);
                }
            }
            catch
            {
                // Ignore locked files from running instances during cleanup.
            }
        }

        private static void PruneUnusedDirectories(string bundleRoot, string activeTargetDirectory)
        {
            try
            {
                string[] childDirectories = Directory.GetDirectories(bundleRoot);
                for (int index = 0; index < childDirectories.Length; index++)
                {
                    string candidateDir = childDirectories[index];
                    if (string.Equals(candidateDir, activeTargetDirectory, StringComparison.OrdinalIgnoreCase))
                    {
                        continue;
                    }

                    string dirName = Path.GetFileName(candidateDir);
                    if (dirName != null && dirName.StartsWith(".staging-", StringComparison.OrdinalIgnoreCase))
                    {
                        DateTime creationUtc = Directory.GetCreationTimeUtc(candidateDir);
                        if (DateTime.UtcNow - creationUtc < TimeSpan.FromMinutes(10))
                        {
                            continue;
                        }
                    }

                    DeleteDirectoryQuietly(candidateDir);
                }
            }
            catch
            {
                // Best-effort cache pruning must not block application launch.
            }
        }

        private static void MigrateStartupRegistryIfInsideBundle(string bundleRootWithSep, string activeExePath)
        {
            try
            {
                using (RegistryKey runKey = Registry.CurrentUser.OpenSubKey(StartupRunKeyPath, true))
                {
                    if (runKey == null)
                    {
                        return;
                    }

                    string existingCommand = runKey.GetValue(StartupValueName) as string;
                    if (string.IsNullOrWhiteSpace(existingCommand))
                    {
                        return;
                    }

                    string existingExePath = existingCommand.Trim().Trim('"');
                    if (existingExePath.StartsWith(bundleRootWithSep, StringComparison.OrdinalIgnoreCase)
                        && !string.Equals(existingExePath, activeExePath, StringComparison.OrdinalIgnoreCase)
                        && File.Exists(activeExePath))
                    {
                        runKey.SetValue(StartupValueName, "\"" + activeExePath + "\"", RegistryValueKind.String);
                    }
                }
            }
            catch
            {
                // Startup migration is best-effort only.
            }
        }
    }
}
