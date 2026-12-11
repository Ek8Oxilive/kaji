"""Politique des mots de passe de Kaji (pentest #450, F6) : la longueur (12) ne suffit pas, `passwordpassword` la respecte.

Refusés : un seul caractère répété ou moins de 5 caractères différents ; un motif court répété (`passwordpassword`, `abcabcabcabc`) ; une suite (`123456789012`, `abcdefghijkl`) ;
un mot courant, seul ou suivi de quelques chiffres (`password1234`, `Azertyuiop2026`) ; le nom du compte. Rien d'autre n'est imposé : pas de règle « une majuscule, un symbole »."""
import re

COMMON = frozenset({
    "password", "passw0rd", "motdepasse", "motdepasse1", "azertyuiop", "azertyuiopqsdf", "qwertyuiop", "qwertzuiop", "administrator", "administrateur", "proxmox", "kajikaji",
    "changeme", "changemenow", "letmein", "letmein123", "welcome", "bienvenue", "iloveyou", "football", "superman", "azertyazerty", "qwertyqwerty", "trustno1", "adminadmin",
})
_SUFFIX = re.compile(r"^(.*?)(\d{0,6})$")


def _repeats(s: str) -> bool:
    return any(len(s) % n == 0 and s == s[:n] * (len(s) // n) for n in range(1, len(s) // 2 + 1))


def _sequence(s: str) -> bool:
    if len(s) < 4:
        return False
    if s.isdigit():                                                  # 1234567890123 : le 9 est suivi du 0
        steps = {(int(b) - int(a)) % 10 for a, b in zip(s, s[1:])}
        return steps in ({1}, {9})
    steps = {ord(b) - ord(a) for a, b in zip(s, s[1:])}
    return steps in ({1}, {-1})


def check(password: str, username: str | None = None) -> str:
    """Le mot de passe, ou `ValueError` (message sans la valeur)."""
    flat = re.sub(r"[^a-z0-9]", "", password.lower())
    base = _SUFFIX.fullmatch(flat).group(1)
    if len(set(password)) < 5 or _repeats(password.lower()) or _repeats(flat) or _sequence(password.lower()) or _sequence(flat):
        raise ValueError("Mot de passe trop prévisible : évite les répétitions et les suites (une phrase de passe longue est idéale)")
    if flat in COMMON or base in COMMON or any(w in flat and len(flat) - len(w) <= 4 for w in COMMON):
        raise ValueError("Mot de passe trop courant : choisis une phrase de passe qui n'est pas un mot connu")
    if username and flat == re.sub(r"[^a-z0-9]", "", username.lower()):
        raise ValueError("Le mot de passe ne doit pas être le nom du compte")
    return password
