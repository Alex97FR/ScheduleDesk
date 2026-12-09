using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Text;
using System.Threading;

namespace ScheduleDesk.Packager
{
    /// <summary>
    /// Safely extracts and caches the verified embedded payload into per-user AppData.
    /// </summary>
    internal static class BundleExtractor
    {
        private const string ReadyMarkerFileName = ".ready";
        private const int MaxEntryCount = 4096;
        private const long MaxTotalExtractedBytes = 1610612736L; // 1.5 GiB upper bound against zip bombs.
        private const int ExtractBufferSize = 65536;

        private static readonly string[] RequiredRelativeFiles = new string[]
        {
            "ScheduleDesk.exe",
            "ScheduleDesk.App.dll",
            "ScheduleDesk-Backend.exe",
            @"runtime\dotnet.exe",
            "terminology.example.json"
        };

        public static string GetBundleRootDirectory()
        {
            string localAppData = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            return Path.Combine(localAppData, "ScheduleDesk", "bundle");
        }

        public static string GetTargetBundleDirectory(BundleDescriptor bundleInfo)
        {
            return Path.Combine(GetBundleRootDirectory(), bundleInfo.ShortHash);
        }

        public static bool IsBundleReady(string targetDirectory, string expectedSha256Hex)
        {
            string markerPath = Path.Combine(targetDirectory, ReadyMarkerFileName);
            if (!File.Exists(markerPath))
            {
                return false;
            }

            try
            {
                string recordedDigest = File.ReadAllText(markerPath, Encoding.UTF8).Trim();
                if (!string.Equals(recordedDigest, expectedSha256Hex, StringComparison.OrdinalIgnoreCase))
                {
                    return false;
                }
            }
            catch
            {
                return false;
            }

            return VerifyRequiredFilesExist(targetDirectory);
        }

        public static string EnsureBundleExtracted(
            FileStream executableStream,
            BundleDescriptor bundleInfo,
            Action<int, int> progressCallback)
        {
            string bundleRoot = GetBundleRootDirectory();
            Directory.CreateDirectory(bundleRoot);
            string targetDirectory = GetTargetBundleDirectory(bundleInfo);

            string mutexName = @"Local\ScheduleDesk-Bundle-" + bundleInfo.ShortHash;
            using (Mutex extractionMutex = new Mutex(false, mutexName))
            {
                bool acquiredLock = AcquireExtractionMutex(extractionMutex);
                try
                {
                    if (IsBundleReady(targetDirectory, bundleInfo.Sha256Hex))
                    {
                        BundleMaintenance.SyncStartupAndPruneOldBundles(bundleRoot, targetDirectory);
                        return targetDirectory;
                    }

                    BundleHeader.VerifyPayloadDigest(executableStream, bundleInfo);
                    ExtractWithStagingSwap(executableStream, bundleInfo, bundleRoot, targetDirectory, progressCallback);
                    BundleMaintenance.SyncStartupAndPruneOldBundles(bundleRoot, targetDirectory);
                    return targetDirectory;
                }
                finally
                {
                    if (acquiredLock)
                    {
                        extractionMutex.ReleaseMutex();
                    }
                }
            }
        }

        private static bool AcquireExtractionMutex(Mutex extractionMutex)
        {
            try
            {
                return extractionMutex.WaitOne(TimeSpan.FromMinutes(3));
            }
            catch (AbandonedMutexException)
            {
                // Previous extractor terminated unexpectedly; clean staging will recover state.
                return true;
            }
        }

        private static void ExtractWithStagingSwap(
            FileStream executableStream,
            BundleDescriptor bundleInfo,
            string bundleRoot,
            string targetDirectory,
            Action<int, int> progressCallback)
        {
            string stagingName = string.Format(".staging-{0}-{1}", bundleInfo.ShortHash, Process.GetCurrentProcess().Id);
            string stagingDirectory = Path.Combine(bundleRoot, stagingName);
            BundleMaintenance.DeleteDirectoryQuietly(stagingDirectory);
            Directory.CreateDirectory(stagingDirectory);

            try
            {
                ExtractArchiveToStaging(executableStream, bundleInfo, stagingDirectory, progressCallback);
                if (!VerifyRequiredFilesExist(stagingDirectory))
                {
                    throw new InvalidDataException("解压后的应用文件不完整。");
                }

                File.WriteAllText(Path.Combine(stagingDirectory, ReadyMarkerFileName), bundleInfo.Sha256Hex, Encoding.UTF8);
                BundleMaintenance.DeleteDirectoryQuietly(targetDirectory);
                BundleMaintenance.MoveDirectoryWithRetry(stagingDirectory, targetDirectory);
            }
            catch
            {
                BundleMaintenance.DeleteDirectoryQuietly(stagingDirectory);
                throw;
            }
        }

        private static void ExtractArchiveToStaging(
            FileStream executableStream,
            BundleDescriptor bundleInfo,
            string stagingDirectory,
            Action<int, int> progressCallback)
        {
            string stagingRootWithSep = Path.GetFullPath(stagingDirectory)
                .TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar)
                + Path.DirectorySeparatorChar;
            long cumulativeBytes = 0;

            using (SubReadStream payloadStream = new SubReadStream(executableStream, bundleInfo.PayloadOffset, bundleInfo.PayloadLength))
            using (ZipArchive payloadArchive = new ZipArchive(payloadStream, ZipArchiveMode.Read, false))
            {
                int totalEntries = payloadArchive.Entries.Count;
                if (totalEntries <= 0 || totalEntries > MaxEntryCount)
                {
                    throw new InvalidDataException("压缩包条目数量异常。");
                }

                byte[] copyBuffer = new byte[ExtractBufferSize];
                for (int entryIndex = 0; entryIndex < totalEntries; entryIndex++)
                {
                    ZipArchiveEntry archiveEntry = payloadArchive.Entries[entryIndex];
                    ExtractSingleEntry(archiveEntry, stagingRootWithSep, copyBuffer, ref cumulativeBytes);
                    if (progressCallback != null)
                    {
                        progressCallback(entryIndex + 1, totalEntries);
                    }
                }
            }
        }

        private static void ExtractSingleEntry(
            ZipArchiveEntry archiveEntry,
            string stagingRootWithSep,
            byte[] copyBuffer,
            ref long cumulativeBytes)
        {
            string normalizedRelative = NormalizeSafeRelativePath(archiveEntry.FullName);
            if (normalizedRelative == null)
            {
                return;
            }

            string destinationPath = Path.GetFullPath(Path.Combine(stagingRootWithSep, normalizedRelative));
            if (!destinationPath.StartsWith(stagingRootWithSep, StringComparison.OrdinalIgnoreCase))
            {
                throw new InvalidDataException("检测到非法的相对路径，已中止解压。");
            }

            if (archiveEntry.FullName.EndsWith("/") || archiveEntry.FullName.EndsWith("\\"))
            {
                Directory.CreateDirectory(destinationPath);
                return;
            }

            if (archiveEntry.Length < 0 || cumulativeBytes + archiveEntry.Length > MaxTotalExtractedBytes)
            {
                throw new InvalidDataException("安装包解压总大小超出安全上限。");
            }

            string parentDirectory = Path.GetDirectoryName(destinationPath);
            if (!string.IsNullOrEmpty(parentDirectory))
            {
                Directory.CreateDirectory(parentDirectory);
            }

            CopyEntryStreamBounded(archiveEntry, destinationPath, copyBuffer, ref cumulativeBytes);
        }

        private static string NormalizeSafeRelativePath(string rawEntryName)
        {
            if (string.IsNullOrWhiteSpace(rawEntryName))
            {
                return null;
            }

            string slashNormalized = rawEntryName.Replace('/', Path.DirectorySeparatorChar).Trim();
            if (slashNormalized.StartsWith(@"\") || slashNormalized.Contains(":"))
            {
                throw new InvalidDataException("安装包包含绝对路径条目。");
            }

            string[] pathSegments = slashNormalized.Split(new char[] { Path.DirectorySeparatorChar }, StringSplitOptions.RemoveEmptyEntries);
            for (int segIndex = 0; segIndex < pathSegments.Length; segIndex++)
            {
                if (pathSegments[segIndex] == "..")
                {
                    throw new InvalidDataException("安装包包含路径穿越条目。");
                }
            }

            return slashNormalized;
        }

        private static void CopyEntryStreamBounded(
            ZipArchiveEntry archiveEntry,
            string destinationPath,
            byte[] copyBuffer,
            ref long cumulativeBytes)
        {
            using (Stream entryStream = archiveEntry.Open())
            using (FileStream targetFileStream = new FileStream(destinationPath, FileMode.Create, FileAccess.Write, FileShare.None))
            {
                int bytesRead;
                while ((bytesRead = entryStream.Read(copyBuffer, 0, copyBuffer.Length)) > 0)
                {
                    cumulativeBytes += bytesRead;
                    if (cumulativeBytes > MaxTotalExtractedBytes)
                    {
                        throw new InvalidDataException("安装包实际解压体积超出安全上限。");
                    }
                    targetFileStream.Write(copyBuffer, 0, bytesRead);
                }
            }
        }

        private static bool VerifyRequiredFilesExist(string baseDirectory)
        {
            for (int index = 0; index < RequiredRelativeFiles.Length; index++)
            {
                string fullFilePath = Path.Combine(baseDirectory, RequiredRelativeFiles[index]);
                if (!File.Exists(fullFilePath))
                {
                    return false;
                }
            }
            return true;
        }
    }
}
