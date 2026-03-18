#!/bin/bash
# Build a SD2SP2 image from a source directory using Linux FAT32 tools.
# Produces a raw FAT32 image with full long filename support.
#
# Usage: ./build_sd2sp2_card.sh <source_dir> [output_image] [size_mb]
#
# Example:
#   ./build_sd2sp2_card.sh /path/to/files sd2sp2.raw 4096

set -e

SOURCE="${1:?Usage: $0 <source_dir> [output_image] [size_mb]}"
IMAGE="${2:-sd2sp2.raw}"
SIZE_MB="${3:-64}"
MNT="/tmp/sd2sp2_mnt"

SKIP=("System Volume Information")

should_include() {
    local name="$1"
    for skip in "${SKIP[@]}"; do
        [[ "$name" == "$skip" ]] && return 1
    done
    return 0
}

if [ ! -d "$SOURCE" ]; then
    echo "Error: source directory '$SOURCE' does not exist" >&2
    exit 1
fi

echo "=== Creating ${SIZE_MB}MB FAT32 image at ${IMAGE} ==="
rm -f "$IMAGE"

# Create sparse file (instant)
truncate -s ${SIZE_MB}M "$IMAGE"

# Format as FAT32 with volume label
mkfs.vfat -F 32 -n SD2SP2 "$IMAGE"

echo "=== Mounting image ==="
sudo mkdir -p "$MNT"
sudo mount -o loop "$IMAGE" "$MNT"

echo "=== Copying files from ${SOURCE} ==="
for entry in "$SOURCE"/*; do
    name=$(basename "$entry")

    if ! should_include "$name"; then
        echo "  SKIP $name"
        continue
    fi

    if [ -d "$entry" ]; then
        echo "  DIR  $name/"
        sudo cp -r "$entry" "$MNT/"
    else
        size=$(stat -c%s "$entry" 2>/dev/null || echo "?")
        echo "  FILE $name ($size bytes)"
        sudo cp "$entry" "$MNT/"
    fi
done

echo ""
echo "=== Contents ==="
ls -la "$MNT/"

echo ""
echo "=== Unmounting ==="
sudo umount "$MNT"
sudo rmdir "$MNT"

echo ""
echo "Done! Image at: $IMAGE"
echo "Size: $(du -h "$IMAGE" | cut -f1)"
