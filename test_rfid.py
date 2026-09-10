from machine import UART, Pin
import time

# O seu código Arduino original usava 115200.
# O módulo "EM18" que estava no comentário usa 9600.
# Se 115200 não funcionar, mude aqui para 9600!
BAUDRATE = 115200 
RX_PIN = 5
TX_PIN = 4 # UART1 TX é o GPIO 4 na Pico

print(f"Testando UART 1 no pino {RX_PIN} a {BAUDRATE} bps...")

# timeout=10 espera até 10ms pelos dados, evitando bugs de leitura rápida demais
uart = UART(1, baudrate=BAUDRATE, tx=Pin(TX_PIN), rx=Pin(RX_PIN), timeout=10)

while True:
    try:
        data = uart.read() # Lê qualquer coisa que chegar
        
        if data:
            print("\n--- Leitura ---")
            print("Bytes Brutos:", data)
            
            hex_str = "".join(["{:02X}".format(b) for b in data])
            print("HEX Bruto:", hex_str)
            
            # Tenta encontrar a tag dentro do frame HEX.
            # O padrão da EPC normalmente tem 24 caracteres (12 bytes) e geralmente vem antes de 2 bytes de CRC (ou no final)
            # Vamos aplicar a lógica de extração.
            epc_tag = ""
            
            # Se vier o padrão antigo "3000":
            if "3000" in hex_str:
                start_idx = hex_str.find("3000") + 4
                epc_tag = hex_str[start_idx:start_idx+24]
            # No seu caso recente a tag parecia estar no final, antes dos 2 últimos bytes. Ex: E280...
            elif "E280" in hex_str:
                start_idx = hex_str.find("E280")
                epc_tag = hex_str[start_idx:start_idx+24]
            elif len(hex_str) >= 28: # Extração genérica se houver um frame longo
                # Assume que a tag de 12 bytes está antes dos últimos 2 bytes de CRC (4 chars hex)
                epc_tag = hex_str[-28:-4]
                
            if len(epc_tag) == 24:
                print("-> Tag EPC Original Encontrada:", epc_tag)
                # O padrão que vocês usavam: "01" no início
                tag_formatada = "01" + epc_tag[2:]
                print("-> Tag Formatada (Final):", tag_formatada)
            else:
                print("-> Não foi possível isolar a tag de 24 caracteres.")
            
        time.sleep(0.05) # Pausa pequena para não travar a CPU
    except KeyboardInterrupt:
        print("\nTeste encerrado.")
        break