# MagentaTV GR για Kodi (ανεπίσημο)

Πρόσθετο για το Kodi που ανοίγει τη **δική σου** ελληνική συνδρομή MagentaTV στην τηλεόραση. [English below](#english)

> Δεν συνδέεται με την Deutsche Telekom, την COSMOTE TELEKOM ή το MagentaTV και δεν έχει την έγκρισή τους. Χρειάζεται ενεργή συνδρομή. Η υπηρεσία μπορεί να αλλάξει οποτεδήποτε και το πρόσθετο να σταματήσει να δουλεύει.

## Τι κάνει

- Σύνδεση με QR από την εφαρμογή Telekom. Δεν ζητά και δεν αποθηκεύει κωδικό.
- Ζωντανά κανάλια του πακέτου σου, με το τι παίζει τώρα και μετά.
- Replay έως 7 ημέρες πίσω και «από την αρχή», όπου το επιτρέπει το κανάλι.
- Ταινίες, σειρές, ντοκιμαντέρ, παιδικά και αναζήτηση.
- Ελληνικοί υπότιτλοι που ανοίγουν μόνοι τους όταν ο ήχος είναι ξένος. Όπου δεν υπάρχουν, ελληνικός ήχος αν τον στέλνει το κανάλι.
- Ρύθμιση ποιότητας έως 1080p.

Δεν δείχνει και δεν ανοίγει τίτλους που θέλουν ενοικίαση ή αγορά. Δεν κατεβάζει και δεν γράφει προγράμματα. Δεν παρακάμπτει την προστασία του περιεχομένου: η αποκωδικοποίηση γίνεται από το Widevine, με την άδεια που δίνει η υπηρεσία στη συνδρομή σου.

## Τι χρειάζεται

- Kodi 21 (Omega) ή νεότερο. Εγκαθίσταται σε Windows, Android, macOS και Linux, αλλά έχει δοκιμαστεί μόνο σε Raspberry Pi 4 με Debian 13.
- InputStream Adaptive. Σε Debian και Raspberry Pi OS: `sudo apt install kodi-inputstream-adaptive`
- Widevine. Αν λείπει, το πρόσθετο προτείνει να το εγκαταστήσει με το InputStream Helper.
- Ενεργή συνδρομή MagentaTV και την εφαρμογή Telekom στο κινητό.

## Εγκατάσταση

1. Κατέβασε το `plugin.video.magentagr-….zip` από τα [Releases](https://github.com/mossygr/plugin.video.magentagr/releases/latest). Μην το αποσυμπιέσεις και μην πάρεις το «Source code».
2. Στο Kodi: Ρυθμίσεις → Πρόσθετα → Εγκατάσταση από αρχείο zip. Την πρώτη φορά το Kodi ζητά να επιτρέψεις τις άγνωστες πηγές.
3. Άνοιξε Πρόσθετα → Πρόσθετα βίντεο → MagentaTV GR.

Αναλυτικά με φωτογραφίες: [οδηγός για κάθε συσκευή](https://mossygr.github.io/posts/magentatv-kodi/).

## Σύνδεση

1. Διάλεξε «Σύνδεση με QR».
2. Στο κινητό άνοιξε την εφαρμογή Telekom → εικόνα προφίλ → Είσοδος με κωδικό QR.
3. Σκάναρε την τηλεόραση. Αν το προφίλ έχει PIN, γράψ' το με το τηλεχειριστήριο. Το PIN δεν αποθηκεύεται.

Το Kodi μετράει ως μία συσκευή της συνδρομής και ισχύει το όριο ταυτόχρονων προβολών. Συσκευές αφαιρείς μόνο από την επίσημη εφαρμογή.

## Ιδιωτικότητα

Η σύνδεση αποθηκεύεται μόνο στο Kodi σου, στον φάκελο `userdata/addon_data/plugin.video.magentagr`. **Μην τον δώσεις σε κανέναν**, γιατί δίνει πρόσβαση στη συνδρομή. Το πρόσθετο μιλά μόνο με τις διευθύνσεις της υπηρεσίας και δεν στέλνει στατιστικά.

## Αν κάτι δεν πάει καλά

- **Κολλάει η εικόνα:** διάλεξε 720p στις ρυθμίσεις. Σε Raspberry Pi έλεγξε πρώτα το τροφοδοτικό.
- **«Παίζει ήδη σε όσες συσκευές επιτρέπει η συνδρομή»:** κλείσε την προβολή σε άλλη συσκευή.
- **Άλλο σφάλμα:** ψάξε στο `kodi.log` γραμμές με `[magentagr]`. Πριν στείλεις ολόκληρο το αρχείο σε κάποιον, σβήσε τις διευθύνσεις των ροών.

## Ανάπτυξη

`python3 -m unittest discover tests` τρέχει τα τεστ χωρίς Kodi και χωρίς λογαριασμό. Το `resources/lib/magenta.py` μιλά με την υπηρεσία, το `main.py` φτιάχνει τα μενού και το `service.py` κρατά τη θέση προβολής όσο παίζει κάτι.

Εφαρμογές τηλεχειρισμού μπορούν να ζητήσουν τις λίστες σε JSON: `?action=channels`, και `&format=json` στα `programmes` και `vod`.

Για το πώς απαντά η πλατφόρμα αναπαραγωγής, σημείο αναφοράς ήταν το [pvr.magenta](https://github.com/nirvana-7777/pvr.magenta). Δεν έχει αντιγραφεί κώδικας.

## Άδεια

[MIT](LICENSE). Μπορείς να το χρησιμοποιήσεις, να το αλλάξεις και να το μοιραστείς, χωρίς εγγύηση.

## English

Unofficial Kodi add-on for **your own** Greek MagentaTV subscription: live channels, 7-day replay, start-over, films, series, search and automatic Greek subtitles. You sign in by scanning a QR code with the Telekom app, and no password is requested or stored. Rentals and purchases are never listed or opened. Nothing is downloaded and content protection is not bypassed: Widevine decrypts with the licence that the service issues to your subscription.

Requires Kodi 21 or newer, InputStream Adaptive and Widevine. Installs on Windows, Android, macOS and Linux, but has only been tested on a Raspberry Pi 4 with Debian 13. The menus are in Greek. Not affiliated with or approved by Deutsche Telekom, COSMOTE TELEKOM or MagentaTV.

Install: download `plugin.video.magentagr-….zip` from [Releases](https://github.com/mossygr/plugin.video.magentagr/releases/latest), do not unpack it, and choose Install from zip file in Kodi. [Step by step guide with photos](https://mossygr.github.io/en/posts/magentatv-kodi/).
