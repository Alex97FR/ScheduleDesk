using System;
using System.IO;
using System.Security.Cryptography;
using System.Text;

namespace ScheduleDesk.Packager
{
    /// <summary>
    /// Metadata describing the embedded payload trailer appended to the stub executable.
    /// </summary>
    internal sealed class BundleDescriptor
    {
        public BundleDescriptor(long payloadOffset, long payloadLength, byte[] sha256Bytes, string sha256Hex)
        {
            PayloadOffset = payloadOffset;
            PayloadLength = payloadLength;
            Sha256Bytes = sha256Bytes;
            Sha256Hex = sha256Hex;
            ShortHash = sha256Hex.Substring(0, 16);
        }

        public long PayloadOffset { get; private set; }
        public long PayloadLength { get; private set; }
        public byte[] Sha256Bytes { get; private set; }
        public string Sha256Hex { get; private set; }
        public string ShortHash { get; private set; }
    }

    /// <summary>
    /// Reads and verifies the 56-byte PE overlay trailer and SHA-256 payload digest.
    /// </summary>
    internal static class BundleHeader
    {
        public const int TrailerSize = 56;
        private const int Sha256ByteLength = 32;
        private const int VerificationBufferSize = 65536;
        private static readonly byte[] TrailerMagic = Encoding.ASCII.GetBytes("SDEXE001");

        public static BundleDescriptor ReadTrailer(FileStream executableStream)
        {
            if (executableStream == null || !executableStream.CanSeek || !executableStream.CanRead)
            {
                throw new InvalidDataException("可执行文件流不可读取。");
            }

            long totalFileLength = executableStream.Length;
            if (totalFileLength < TrailerSize)
            {
                throw new InvalidDataException("安装包尾部校验头缺失或文件已损坏。");
            }

            byte[] trailerBytes = new byte[TrailerSize];
            executableStream.Seek(totalFileLength - TrailerSize, SeekOrigin.Begin);
            ReadExactBytes(executableStream, trailerBytes, TrailerSize);

            for (int magicIndex = 0; magicIndex < TrailerMagic.Length; magicIndex++)
            {
                if (trailerBytes[48 + magicIndex] != TrailerMagic[magicIndex])
                {
                    throw new InvalidDataException("未检测到有效的 ScheduleDesk 单文件打包标识。");
                }
            }

            long payloadOffset = ReadInt64LittleEndian(trailerBytes, 0);
            long payloadLength = ReadInt64LittleEndian(trailerBytes, 8);
            if (payloadOffset <= 0 || payloadLength <= 0 || payloadOffset + payloadLength + TrailerSize != totalFileLength)
            {
                throw new InvalidDataException("内嵌安装包长度校验失败，文件可能已损坏。");
            }

            byte[] expectedSha256 = new byte[Sha256ByteLength];
            Buffer.BlockCopy(trailerBytes, 16, expectedSha256, 0, Sha256ByteLength);
            return new BundleDescriptor(payloadOffset, payloadLength, expectedSha256, BytesToLowerHex(expectedSha256));
        }

        public static void VerifyPayloadDigest(FileStream executableStream, BundleDescriptor bundleInfo)
        {
            executableStream.Seek(bundleInfo.PayloadOffset, SeekOrigin.Begin);
            byte[] chunkBuffer = new byte[VerificationBufferSize];
            long remainingBytes = bundleInfo.PayloadLength;

            using (SHA256 sha256Hasher = SHA256.Create())
            {
                while (remainingBytes > 0)
                {
                    int requestedCount = remainingBytes > chunkBuffer.Length ? chunkBuffer.Length : (int)remainingBytes;
                    int bytesRead = executableStream.Read(chunkBuffer, 0, requestedCount);
                    if (bytesRead <= 0)
                    {
                        throw new EndOfStreamException("读取内嵌资源时意外到达文件末尾。");
                    }
                    sha256Hasher.TransformBlock(chunkBuffer, 0, bytesRead, null, 0);
                    remainingBytes -= bytesRead;
                }

                sha256Hasher.TransformFinalBlock(new byte[0], 0, 0);
                if (!AreDigestsEqual(bundleInfo.Sha256Bytes, sha256Hasher.Hash))
                {
                    throw new InvalidDataException("安装包 SHA-256 完整性校验失败，请重新下载发布文件。");
                }
            }
        }

        private static void ReadExactBytes(Stream sourceStream, byte[] targetBuffer, int byteCount)
        {
            int totalRead = 0;
            while (totalRead < byteCount)
            {
                int bytesRead = sourceStream.Read(targetBuffer, totalRead, byteCount - totalRead);
                if (bytesRead <= 0)
                {
                    throw new EndOfStreamException("读取尾部头信息失败。");
                }
                totalRead += bytesRead;
            }
        }

        private static long ReadInt64LittleEndian(byte[] sourceBytes, int startIndex)
        {
            long assembledValue = 0;
            for (int byteOffset = 0; byteOffset < 8; byteOffset++)
            {
                assembledValue |= ((long)sourceBytes[startIndex + byteOffset]) << (byteOffset * 8);
            }
            return assembledValue;
        }

        private static string BytesToLowerHex(byte[] rawDigest)
        {
            StringBuilder hexBuilder = new StringBuilder(rawDigest.Length * 2);
            for (int index = 0; index < rawDigest.Length; index++)
            {
                hexBuilder.Append(rawDigest[index].ToString("x2"));
            }
            return hexBuilder.ToString();
        }

        private static bool AreDigestsEqual(byte[] expectedDigest, byte[] actualDigest)
        {
            if (expectedDigest == null || actualDigest == null || expectedDigest.Length != actualDigest.Length)
            {
                return false;
            }

            int diffAccumulator = 0;
            for (int index = 0; index < expectedDigest.Length; index++)
            {
                diffAccumulator |= expectedDigest[index] ^ actualDigest[index];
            }
            return diffAccumulator == 0;
        }
    }

    /// <summary>
    /// Exposes a bounded seekable read-only window over an existing file stream without closing it.
    /// </summary>
    internal sealed class SubReadStream : Stream
    {
        private readonly Stream _underlyingStream;
        private readonly long _windowOffset;
        private readonly long _windowLength;
        private long _cursorPosition;

        public SubReadStream(Stream underlyingStream, long windowOffset, long windowLength)
        {
            _underlyingStream = underlyingStream;
            _windowOffset = windowOffset;
            _windowLength = windowLength;
            _cursorPosition = 0;
        }

        public override bool CanRead { get { return true; } }
        public override bool CanSeek { get { return true; } }
        public override bool CanWrite { get { return false; } }
        public override long Length { get { return _windowLength; } }

        public override long Position
        {
            get { return _cursorPosition; }
            set { Seek(value, SeekOrigin.Begin); }
        }

        public override int Read(byte[] destinationBuffer, int offset, int count)
        {
            long remaining = _windowLength - _cursorPosition;
            if (remaining <= 0 || count <= 0)
            {
                return 0;
            }

            int boundedCount = remaining < count ? (int)remaining : count;
            _underlyingStream.Seek(_windowOffset + _cursorPosition, SeekOrigin.Begin);
            int bytesRead = _underlyingStream.Read(destinationBuffer, offset, boundedCount);
            _cursorPosition += bytesRead;
            return bytesRead;
        }

        public override long Seek(long offset, SeekOrigin origin)
        {
            long candidatePosition;
            if (origin == SeekOrigin.Begin)
            {
                candidatePosition = offset;
            }
            else if (origin == SeekOrigin.Current)
            {
                candidatePosition = _cursorPosition + offset;
            }
            else
            {
                candidatePosition = _windowLength + offset;
            }

            if (candidatePosition < 0)
            {
                throw new IOException("尝试定位到子流起始位置之前。");
            }

            _cursorPosition = candidatePosition > _windowLength ? _windowLength : candidatePosition;
            return _cursorPosition;
        }

        public override void Flush() { }
        public override void SetLength(long value) { throw new NotSupportedException(); }
        public override void Write(byte[] buffer, int offset, int count) { throw new NotSupportedException(); }
    }
}
