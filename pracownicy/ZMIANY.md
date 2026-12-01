# Zmiany - dostęp do hurtowni Modna Kiecka w Claude Code

Najnowsze na górze. Przy aktualizacji (CZĘŚĆ 7 instrukcji) Claude pokazuje wpisy, których jeszcze nie było.

## 01.12.2026

- **Kontekst firmy w serwerze:** `load_project` zwraca teraz bazową wiedzę o Modnej Kiecce (kanały sprzedaży
  z aplikacją, jakie dane są i jakich nie ma, projekty, ostatnie wnioski i hipotezy). Nowe narzędzie
  `search_context` przeszukuje context log i dokumenty kontekstu; `read_document("kontekst/<obszar>")` daje szczegóły.
- Zasady (`CLAUDE.md`): nowa sekcja „Kontekst firmy - zanim odpowiesz". Po aktualizacji zrób `/exit` i ponownie `claude`.

## 13.11.2026

- Konto **Biuro Modna Kiecka** (`modna-kiecka-biuro`) - piąte konto, te same uprawnienia (tylko odczyt).
- Instrukcja: nowa CZĘŚĆ 7 „Aktualizacja” (jak i kiedy aktualizować serwer, zasady i biblioteki).
- Pierwsza wersja instrukcji dla pracowników: konta Modna Kiecka 1-4, audyt środowiska, instalacja prowadzona
  przez Claude Code, klucz w `~/.modnakiecka`, zapytania wzorcowe P1-P7, pierwszy raport HTML.
- Sprzedaż liczona bez zamówień anulowanych i nieopłaconych („Oczekujące na wpłatę”).
- Serwer: biblioteka `mcp` przypięta do wersji 1.x (wersja 2.x nie jest zgodna z serwerem).
