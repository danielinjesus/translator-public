from pathlib import Path

from scripts import deploy_key


def test_repo_name_from_https_and_ssh_urls():
    for url in ("https://github.com/danielinjesus/translator.git", "https://github.com/danielinjesus/translator",
                "git@github.com:danielinjesus/translator.git"):
        assert deploy_key.repo_name(url) == "danielinjesus/translator"


def test_ssh_command_uses_only_the_deploy_key_and_githubs_published_host_keys():
    cmd = deploy_key.ssh_command(Path(r"C:\Users\x y\.ssh\k"), Path(r"C:\Users\x y\.ssh\kh"))
    assert '-i "C:/Users/x y/.ssh/k"' in cmd                        # git's shell would eat backslashes
    assert "IdentitiesOnly=yes" in cmd and "StrictHostKeyChecking=yes" in cmd
    assert deploy_key.known_hosts_text({"ssh_keys": ["ssh-ed25519 AAA", "ssh-rsa BBB"]}) == \
        "github.com ssh-ed25519 AAA\ngithub.com ssh-rsa BBB\n"
