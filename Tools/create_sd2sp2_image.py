#!/usr/bin/env python3
"""
Creates a raw SD card image with a FAT filesystem for use with Dolphin's
virtual SD2SP2 device.

Automatically selects FAT16 (<=2 GB) or FAT32 (>2 GB) as appropriate.
No external tools (mkfs, etc.) are required.

Usage:
    python create_sd2sp2_image.py [output_path] [size_mb]

Defaults:
    output_path = sd2sp2.raw
    size_mb     = 64
"""

import struct
import sys
import os


def create_fat_image(path: str, size_mb: int) -> None:
    if size_mb < 4:
        raise ValueError("Size must be at least 4 MB")

    use_fat32 = size_mb > 2048
    bytes_per_sector = 512
    total_size = size_mb * 1024 * 1024
    total_sectors = total_size // bytes_per_sector

    if use_fat32:
        _create_fat32(path, total_size, total_sectors, bytes_per_sector)
    else:
        _create_fat16(path, total_size, total_sectors, bytes_per_sector)


def _pick_cluster_size_fat16(size_mb):
    if size_mb <= 16:
        return 4
    elif size_mb <= 128:
        return 8
    elif size_mb <= 512:
        return 16
    else:
        return 32


def _pick_cluster_size_fat32(size_mb):
    if size_mb <= 256:
        return 8       # 4 KB
    elif size_mb <= 8192:
        return 16      # 8 KB
    elif size_mb <= 16384:
        return 32      # 16 KB
    elif size_mb <= 32768:
        return 64      # 32 KB
    else:
        return 128     # 64 KB


def _create_fat16(path, total_size, total_sectors, bps):
    size_mb = total_size // (1024 * 1024)
    sectors_per_cluster = _pick_cluster_size_fat16(size_mb)
    reserved_sectors = 1
    num_fats = 2
    root_entry_count = 512
    root_dir_sectors = (root_entry_count * 32 + bps - 1) // bps

    fat_sectors = 1
    for _ in range(20):
        data_sectors = total_sectors - reserved_sectors - root_dir_sectors - (num_fats * fat_sectors)
        clusters = data_sectors // sectors_per_cluster
        needed = ((clusters + 2) * 2 + bps - 1) // bps
        if needed == fat_sectors:
            break
        fat_sectors = needed

    data_start = reserved_sectors + num_fats * fat_sectors + root_dir_sectors

    boot = bytearray(bps)
    boot[0:3] = b'\xEB\x3C\x90'
    boot[3:11] = b'DOLPHIN '
    struct.pack_into('<H', boot, 11, bps)
    boot[13] = sectors_per_cluster
    struct.pack_into('<H', boot, 14, reserved_sectors)
    boot[16] = num_fats
    struct.pack_into('<H', boot, 17, root_entry_count)
    if total_sectors < 0x10000:
        struct.pack_into('<H', boot, 19, total_sectors)
    else:
        struct.pack_into('<H', boot, 19, 0)
        struct.pack_into('<I', boot, 32, total_sectors)
    boot[21] = 0xF8
    struct.pack_into('<H', boot, 22, fat_sectors)
    struct.pack_into('<H', boot, 24, 63)
    struct.pack_into('<H', boot, 26, 255)
    boot[36] = 0x80
    boot[38] = 0x29
    struct.pack_into('<I', boot, 39, 0x444F4C50)
    boot[43:54] = b'SD2SP2     '
    boot[54:62] = b'FAT16   '
    boot[510] = 0x55
    boot[511] = 0xAA

    fat = bytearray(fat_sectors * bps)
    fat[0:4] = b'\xF8\xFF\xFF\xFF'

    root_dir = bytearray(root_dir_sectors * bps)
    root_dir[0:11] = b'SD2SP2     '
    root_dir[11] = 0x08

    _write_image(path, boot, fat, num_fats, root_dir, total_size, data_start, bps)

    print(f"Created SD2SP2 image: {path}")
    print(f"  Size: {size_mb} MB ({total_size:,} bytes)")
    print(f"  Filesystem: FAT16")
    print(f"  Clusters: {clusters} x {sectors_per_cluster * bps // 1024} KB")
    print(f"  Data start: sector {data_start}")


def _create_fat32(path, total_size, total_sectors, bps):
    size_mb = total_size // (1024 * 1024)
    sectors_per_cluster = _pick_cluster_size_fat32(size_mb)
    reserved_sectors = 32
    num_fats = 2
    root_cluster = 2

    # Calculate FAT size for FAT32 (4 bytes per entry)
    fat_sectors = 1
    for _ in range(30):
        data_sectors = total_sectors - reserved_sectors - (num_fats * fat_sectors)
        clusters = data_sectors // sectors_per_cluster
        needed = ((clusters + 2) * 4 + bps - 1) // bps
        if needed == fat_sectors:
            break
        fat_sectors = needed

    data_start = reserved_sectors + num_fats * fat_sectors

    # --- Boot sector ---
    boot = bytearray(bps)
    boot[0:3] = b'\xEB\x58\x90'
    boot[3:11] = b'DOLPHIN '
    struct.pack_into('<H', boot, 11, bps)
    boot[13] = sectors_per_cluster
    struct.pack_into('<H', boot, 14, reserved_sectors)
    boot[16] = num_fats
    struct.pack_into('<H', boot, 17, 0)          # root_entry_count = 0 for FAT32
    struct.pack_into('<H', boot, 19, 0)          # total_sectors_16 = 0
    boot[21] = 0xF8
    struct.pack_into('<H', boot, 22, 0)          # fat_sectors_16 = 0
    struct.pack_into('<H', boot, 24, 63)
    struct.pack_into('<H', boot, 26, 255)
    struct.pack_into('<I', boot, 28, 0)          # hidden sectors
    struct.pack_into('<I', boot, 32, total_sectors)
    # FAT32-specific fields (offset 36+)
    struct.pack_into('<I', boot, 36, fat_sectors) # BPB_FATSz32
    struct.pack_into('<H', boot, 40, 0)          # BPB_ExtFlags
    struct.pack_into('<H', boot, 42, 0)          # BPB_FSVer
    struct.pack_into('<I', boot, 44, root_cluster) # BPB_RootClus
    struct.pack_into('<H', boot, 48, 1)          # BPB_FSInfo
    struct.pack_into('<H', boot, 50, 6)          # BPB_BkBootSec
    # Extended boot record
    boot[64] = 0x80                              # drive number
    boot[66] = 0x29                              # ext boot sig
    struct.pack_into('<I', boot, 67, 0x444F4C50) # volume serial
    boot[71:82] = b'SD2SP2     '                 # volume label
    boot[82:90] = b'FAT32   '                    # fs type
    boot[510] = 0x55
    boot[511] = 0xAA

    # --- FSInfo sector (sector 1) ---
    fsinfo = bytearray(bps)
    struct.pack_into('<I', fsinfo, 0, 0x41615252)     # lead sig
    struct.pack_into('<I', fsinfo, 484, 0x61417272)   # struc sig
    free_clusters = clusters - 1  # root dir uses cluster 2
    struct.pack_into('<I', fsinfo, 488, free_clusters) # free count
    struct.pack_into('<I', fsinfo, 492, 3)            # next free cluster
    fsinfo[510] = 0x55
    fsinfo[511] = 0xAA

    # --- FAT table ---
    fat = bytearray(fat_sectors * bps)
    # Entry 0: media byte
    struct.pack_into('<I', fat, 0, 0x0FFFFFF8)
    # Entry 1: end-of-chain
    struct.pack_into('<I', fat, 4, 0x0FFFFFFF)
    # Entry 2: root directory cluster (end-of-chain)
    struct.pack_into('<I', fat, 8, 0x0FFFFFFF)

    # --- Root directory (one cluster of zeros + volume label) ---
    root_dir_data = bytearray(sectors_per_cluster * bps)
    root_dir_data[0:11] = b'SD2SP2     '
    root_dir_data[11] = 0x08

    # --- Write image ---
    with open(path, 'wb') as f:
        # Reserved region (32 sectors)
        f.write(boot)
        f.write(fsinfo)
        # Sectors 2-5: zeros
        f.write(bytes(4 * bps))
        # Sector 6: backup boot sector
        f.write(boot)
        # Sector 7: backup FSInfo
        f.write(fsinfo)
        # Sectors 8-31: zeros
        f.write(bytes((reserved_sectors - 8) * bps))
        # FAT tables
        for _ in range(num_fats):
            f.write(fat)
        # Root directory cluster (cluster 2)
        f.write(root_dir_data)
        # Remaining data area — use seek+truncate for sparse file (fast on NTFS)
        f.seek(total_size - 1)
        f.write(b'\x00')
        f.truncate(total_size)

    print(f"Created SD2SP2 image: {path}")
    print(f"  Size: {size_mb} MB ({total_size:,} bytes)")
    print(f"  Filesystem: FAT32")
    print(f"  Clusters: {clusters} x {sectors_per_cluster * bps // 1024} KB")
    print(f"  Data start: sector {data_start}")


def _write_image(path, boot, fat, num_fats, root_dir, total_size, data_start, bps):
    with open(path, 'wb') as f:
        f.write(boot)
        for _ in range(num_fats):
            f.write(fat)
        f.write(root_dir)
        # Sparse fill — seek to end for fast creation
        f.seek(total_size - 1)
        f.write(b'\x00')
        f.truncate(total_size)


def main():
    output = sys.argv[1] if len(sys.argv) > 1 else "sd2sp2.raw"
    size = int(sys.argv[2]) if len(sys.argv) > 2 else 64

    if os.path.exists(output):
        resp = input(f"'{output}' already exists. Overwrite? [y/N] ")
        if resp.lower() != 'y':
            print("Aborted.")
            sys.exit(1)

    create_fat_image(output, size)


if __name__ == '__main__':
    main()
