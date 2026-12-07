#!/usr/bin/env bash
# Sign an AvialSync .app, or notarize and staple a built disk image.
#
# Release CI runs this only when the signing secrets exist, so an unsigned
# build stays possible for forks and for local work (BLUEPRINT.md Phase 5:
# "signing/notarization steps stubbed behind secrets-present conditionals").
# Every credential arrives through the environment; nothing is read from a
# developer's login keychain, because CI has none.
#
#   sign_notarize.sh sign     dist/AvialSync.app
#   sign_notarize.sh adhoc    dist/AvialSync.app
#   sign_notarize.sh notarize installer-output/AvialSync.dmg
#
# Environment:
#   MACOS_CERTIFICATE_P12       base64 of a Developer ID Application .p12
#   MACOS_CERTIFICATE_PASSWORD  password for that .p12
#   MACOS_SIGNING_IDENTITY      e.g. "Developer ID Application: Name (TEAMID)"
#   MACOS_NOTARY_APPLE_ID       Apple ID for notarytool          (notarize)
#   MACOS_NOTARY_PASSWORD       app-specific password            (notarize)
#   MACOS_NOTARY_TEAM_ID        team identifier                  (notarize)
set -euo pipefail

action=${1:?"usage: sign_notarize.sh <sign|adhoc|notarize> <path>"}
target=${2:?"usage: sign_notarize.sh <sign|adhoc|notarize> <path>"}

require_env() {
    for name in "$@"; do
        if [ -z "${!name:-}" ]; then
            echo "sign_notarize.sh: $name is not set; refusing to continue." >&2
            exit 1
        fi
    done
}

sign_app() {
    require_env MACOS_CERTIFICATE_P12 MACOS_CERTIFICATE_PASSWORD MACOS_SIGNING_IDENTITY
    local keychain certificate
    keychain="$RUNNER_TEMP/avialsync-signing.keychain-db"
    certificate="$RUNNER_TEMP/avialsync-certificate.p12"
    # A throwaway keychain, removed on exit however this script ends: the
    # certificate must not outlive the job that imported it.
    trap 'security delete-keychain "$keychain" 2>/dev/null || true; rm -f "$certificate"' EXIT

    printf '%s' "$MACOS_CERTIFICATE_P12" | base64 --decode > "$certificate"
    security create-keychain -p "$MACOS_CERTIFICATE_PASSWORD" "$keychain"
    security set-keychain-settings -lut 21600 "$keychain"
    security unlock-keychain -p "$MACOS_CERTIFICATE_PASSWORD" "$keychain"
    security import "$certificate" -k "$keychain" \
        -P "$MACOS_CERTIFICATE_PASSWORD" -T /usr/bin/codesign
    security set-key-partition-list -S apple-tool:,apple: \
        -s -k "$MACOS_CERTIFICATE_PASSWORD" "$keychain" > /dev/null
    security list-keychain -d user -s "$keychain" login.keychain-db

    # --deep is deprecated and skips nested code; sign inner Mach-O files and
    # frameworks bottom-up first, then Contents/MacOS helpers and the outer
    # bundle with hardened-runtime entitlements.
    local entitlements
    entitlements="$(cd "$(dirname "$0")" && pwd)/entitlements.plist"
    while IFS= read -r -d '' binary; do
        codesign --force --timestamp --options runtime \
            --sign "$MACOS_SIGNING_IDENTITY" "$binary"
    done < <(find "$target/Contents" -type f \( -name '*.dylib' -o -name '*.so' \) -print0)
    while IFS= read -r -d '' framework; do
        codesign --force --timestamp --options runtime \
            --sign "$MACOS_SIGNING_IDENTITY" "$framework"
    done < <(find "$target/Contents" -depth -type d -name '*.framework' -print0)
    if [ -d "$target/Contents/MacOS" ]; then
        while IFS= read -r -d '' executable; do
            codesign --force --timestamp --options runtime \
                --entitlements "$entitlements" \
                --sign "$MACOS_SIGNING_IDENTITY" "$executable"
        done < <(find "$target/Contents/MacOS" -type f -print0)
    fi
    codesign --force --timestamp --options runtime \
        --entitlements "$entitlements" \
        --sign "$MACOS_SIGNING_IDENTITY" "$target"
    codesign --verify --deep --strict --verbose=2 "$target"
}

notarize_dmg() {
    require_env MACOS_NOTARY_APPLE_ID MACOS_NOTARY_PASSWORD MACOS_NOTARY_TEAM_ID
    xcrun notarytool submit "$target" \
        --apple-id "$MACOS_NOTARY_APPLE_ID" \
        --password "$MACOS_NOTARY_PASSWORD" \
        --team-id "$MACOS_NOTARY_TEAM_ID" \
        --wait
    # Stapling is what lets the image open without a network round trip.
    xcrun stapler staple "$target"
    xcrun stapler validate "$target"
}

adhoc_sign_app() {
    # Official macOS releases ship as unsigned/ad-hoc open-source bundles (not
    # via the Apple App Store; D-261). Nested wheels carry third-party vendor
    # Team IDs while the main executable is ad-hoc signed, which would cause
    # LaunchServices/amfid on Apple Silicon to kill the bundle even after the
    # user approves Gatekeeper ("Open Anyway"). Re-sign every nested Mach-O
    # binary (including extensionless helpers) and framework bottom-up with a
    # uniform ad-hoc signature ("-"), seal the .app, and verify that no vendor
    # TeamIdentifier survived anywhere inside Contents/.
    while IFS= read -r -d '' candidate; do
        case "$candidate" in
            *.dylib|*.so)
                codesign --force --sign - "$candidate"
                ;;
            *)
                if [ -x "$candidate" ] && file -b "$candidate" | grep -q 'Mach-O'; then
                    codesign --force --sign - "$candidate"
                fi
                ;;
        esac
    done < <(find "$target/Contents" -path "$target/Contents/MacOS" -prune -o -type f -print0)
    while IFS= read -r -d '' framework; do
        codesign --force --sign - "$framework"
    done < <(find "$target/Contents" -depth -type d -name '*.framework' -print0)
    if [ -d "$target/Contents/MacOS" ]; then
        while IFS= read -r -d '' executable; do
            codesign --force --sign - "$executable"
        done < <(find "$target/Contents/MacOS" -type f -print0)
    fi
    codesign --force --sign - "$target"
    codesign --verify --deep --strict --verbose=2 "$target"

    while IFS= read -r -d '' candidate; do
        if [[ "$candidate" == *.dylib || "$candidate" == *.so || -x "$candidate" ]] && \
           file -b "$candidate" | grep -q 'Mach-O'; then
            local team_line
            team_line=$(codesign -dv "$candidate" 2>&1 | grep '^TeamIdentifier=' || true)
            if [ -n "$team_line" ] && [ "$team_line" != "TeamIdentifier=not set" ]; then
                echo "sign_notarize.sh: residual vendor Team ID on $candidate ($team_line)" >&2
                exit 1
            fi
        fi
    done < <(find "$target/Contents" -type f -print0)
}

case "$action" in
    sign) sign_app ;;
    adhoc) adhoc_sign_app ;;
    notarize) notarize_dmg ;;
    *)
        echo "sign_notarize.sh: unknown action '$action'; use sign, adhoc, or notarize." >&2
        exit 1
        ;;
esac
