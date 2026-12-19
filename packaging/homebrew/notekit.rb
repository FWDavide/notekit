# Homebrew formula for notekit, for the tap repository FWDavide/homebrew-notekit
# (`brew tap FWDavide/notekit`).
#
# Before publishing: tag the release, and fill in `sha256` from that tag's
# archive (`brew fetch --build-from-source ./notekit.rb` prints it).
#
# It builds both Swift helpers from source and installs the Python package into
# a private virtualenv. notekit finds the helpers next to its own Python
# (`notekit/helpers.py`), so nothing depends on a clone.
class Notekit < Formula
  include Language::Python::Virtualenv

  desc "Read and edit Apple Notes without silently losing links, images or tags"
  homepage "https://github.com/FWDavide/notekit"
  url "https://github.com/FWDavide/notekit/archive/refs/tags/v0.1.0.tar.gz"
  sha256 "FILL_IN_FROM_THE_RELEASE_ARCHIVE"
  license "MIT"

  depends_on xcode: ["16.0", :build]
  depends_on :macos
  depends_on "python@3.13"

  def install
    cd "bridge" do
      system "swift", "build", "-c", "release", "--disable-sandbox"
      (libexec/"bin").install ".build/release/notekit-bridge", ".build/release/notekit-native"
    end
    virtualenv_install_with_resources
  end

  def caveats
    <<~EOS
      notekit needs, for the terminal app you run it from:
        Full Disk Access   to read the Notes database
        Automation (Notes) for headless writes
        Accessibility      only for the paste path (edit --path paste)
      Check them with: notekit doctor
    EOS
  end

  test do
    assert_match version.to_s, shell_output("#{bin}/notekit --version")
  end
end
