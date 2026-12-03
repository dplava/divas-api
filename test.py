import os, base64, json
from generate_oai_xml import validate_token, validate_dateTime




def main():
    
    test_json = '{"metadataPrefix": "dplava", "set": "wvu:storer", "from": "2026-11-01", "until": "2026-12-31", "cursor": 200}'
    
    date = "2026-01-01"
    
    #print(validate_dateTime(date, "until"))
    
    resumptionToken = base64.urlsafe_b64encode(test_json.encode("utf-8")).decode("utf-8").rstrip("=")
    
    resumptionToken_valid = validate_token(resumptionToken)
    
    print(resumptionToken_valid)
    
if __name__=="__main__":
    main()
  