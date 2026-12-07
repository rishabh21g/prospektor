"""Common passwords refused at sign-up and on every change.

Only entries of 10 characters or more can ever match, because shorter passwords are refused by
length first. Compared after NFKC and case folding.
"""

_WORDS = """
1234567890 12345678910 123456789a 1234567891 0123456789 0987654321 1q2w3e4r5t 1q2w3e4r5t6y
1qaz2wsx3edc qwertyuiop qwertyuiop123 qwerty12345 qwerty123456 qazwsxedcrfv q1w2e3r4t5 q1w2e3r4t5y6
zaq12wsxcde3 1234qwerasdf asdfghjkl1 asdfghjkl123 asdfghjkl; zxcvbnm123 zxcvbnm,./ 1qazxsw23edc
password12 password123 password1234 password12345 password1! password123! passw0rd123 p@ssw0rd123
p@ssword123 passwordpassword password2024 password2025 password2026 mypassword mypassword1
mypassword123 newpassword changeme123 changemenow letmein123 letmein1234 welcome123 welcome1234
welcome2024 welcome2025 welcome2026 iloveyou12 iloveyou123 iloveyou1234 iloveyou2 iloveyouall
iloveyousomuch ilovemyself ilovemyfamily ilovejesus loveyouforever foreverlove administrator
administrator1 admin12345 admin123456 adminadmin administrador rootrootroot superman123
batman12345 spiderman1 spiderman123 pokemon123 princess12 princess123 sunshine12 sunshine123
football12 football123 baseball12 baseball123 basketball basketball1 basketball12 volleyball
cheerleader skateboard snowboarding motorcycle butterfly1 butterfly123 strawberry blackberry
blueberry1 chocolate1 chocolate123 cheesecake starwars123 startrek123 liverpool1 liverpool123
manchester manchester1 manutd1234 chelsea123 arsenal123 barcelona1 barcelona123 realmadrid
realmadrid1 juventus123 michael123 michelle12 michelle123 jennifer12 jennifer123 jessica123
jonathan12 jonathan123 christian1 christian123 christopher christopher1 elizabeth1 elizabeth123
alexander1 alexander123 alexandria samantha12 samantha123 stephanie1 stephanie123 valentina1
sebastian1 sebastian123 anthony123 anthony1234 brandon123 william123 charlie123 danielle12
danielle123 nicholas12 nicholas123 victoria12 victoria123 september1 september123 november12
november123 december12 december123 february12 summer2024 summer2025 summer2026 winter2024
winter2025 winter2026 spring2024 spring2025 spring2026 autumn2025 monkey1234 dragon1234
shadow1234 master1234 hunter1234 killer1234 soccer1234 hockey1234 tigger1234 abcdefghij
abcdefghijk abcdefghijkl abcd123456 abc1234567 a123456789 a1234567890 aa12345678 zz12345678
1111111111 0000000000 2222222222 3333333333 5555555555 6666666666 7777777777 8888888888
9999999999 1212121212 1231231234 1122334455 1234512345 123123123123 12341234 123456789012
1234567890123 12345678901 987654321a 1029384756 102030405060 147258369a 159753456a aaaaaaaaaa
qqqqqqqqqq zzzzzzzzzz asdasdasdasd qweqweqwe1 qweasdzxc1 qweasdzxc123 qwe123qwe123 asd123asd123
trustno1234 whatever123 whatever12 nothing123 secret1234 secret12345 computer12 computer123
internet12 internet123 samsung123 samsung1234 iphone1234 google1234 googlegoogle facebook12
facebook123 instagram1 instagram123 linkedin123 microsoft1 microsoft123 windows123 fuckyou123
fuckyou1234 fuckoff1234 motherfucker motherfucker1 sexygirl123 hello12345 hello123456 hellohello
helloworld helloworld1 testtest12 testtesttest test123456 test1234567 temp123456 temporary1
default123 guest12345 user123456 login12345 pass123456 pass1234567 passpass12 thisismypassword
correcthorsebatterystaple opensesame letmeinnow prospektor prospektor1 prospektor123
"""

COMMON_PASSWORDS = frozenset(_WORDS.split())
