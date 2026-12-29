# A copy of Formula/notekit.rb in the tap FWDavide/homebrew-notekit, which is
# the one `brew install FWDavide/notekit/notekit` uses. Keep the two the same.
#
#   brew install FWDavide/notekit/notekit
#
# For a new release: tag it in FWDavide/notekit, set `url` to the tag's
# archive and `sha256` to that archive's hash
# (`curl -fsSL <url> | shasum -a 256`), then check it with
# `brew audit --strict FWDavide/notekit/notekit`.
#
# It builds both Swift helpers from source and installs the Python package into
# a private virtualenv. notekit finds the helpers next to its own Python
# (`notekit/helpers.py`), so nothing depends on a clone.
class Notekit < Formula
  include Language::Python::Virtualenv

  desc "Read and edit Apple Notes without silently losing links, images or tags"
  homepage "https://github.com/FWDavide/notekit"
  url "https://github.com/FWDavide/notekit/archive/refs/tags/v0.0.10.tar.gz"
  sha256 "a28c404d24460573e6a9b853df60c48fe6d824633029c0dff20e7e21fe94a53b"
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
